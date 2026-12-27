/* 坚果云配置与待处理列表。启动时只检查，预览和确认沿用 Muse 的导入流程。 */
(() => {
  const html = `
    <div class="settings-caption"><h4>坚果云同步</h4><span id="davState"></span></div>
    <div class="media-cleanup-actions">
      <button class="btn btn-primary" id="davSync">同步</button>
      <select id="davQueue" class="mini" aria-label="待预览操作包" hidden></select>
    </div>
    <p class="tip" id="davStatus" role="status"></p>
    <details class="source-settings" id="davSettings">
      <summary>WebDAV 连接设置</summary>
      <fieldset id="davFields" disabled>
        <div class="form-item"><label for="davUrl">WebDAV 地址</label><input id="davUrl" type="url" spellcheck="false"></div>
        <div class="form-item"><label for="davFolder">交换文件夹名</label><input id="davFolder"></div>
        <div class="form-item"><label for="davAccount">账号</label><input id="davAccount" autocomplete="off" spellcheck="false"></div>
        <div class="form-item"><label for="davPassword">第三方应用密码</label><input id="davPassword" type="password" autocomplete="new-password"></div>
        <p class="tip">请在坚果云安全选项中生成第三方应用密码，勿填主密码。保存后，启动和同步时会上传变更的镜像，确认导入后会回传结果。</p>
        <div class="media-cleanup-actions">
          <button class="btn btn-sm" id="davTest">测试连接</button>
          <button class="btn btn-sm" id="davSave">保存同步设置</button>
          <button class="btn btn-sm" id="davClear" hidden>清除应用密码</button>
        </div>
      </fieldset>
      <p class="tip" id="davConfigStatus" role="status"></p>
    </details>
    <div class="media-cleanup-actions">
      <button class="btn" id="coverExport">导出封面包</button>
      <button class="btn" id="coverSync">同步封面到坚果云</button>
    </div>
    <p class="tip" id="coverPackStatus" role="status">ZIP 包含全部可用缩略图和清单。同步仅上传新增或变化的封面。</p>`;

  function create({api, el, toast, importBundle}) {
    const post = (action, body = {}) => api('/api/exchange/' + action, {method:'POST', body});
    const fields = {url:'#davUrl', folder:'#davFolder', account:'#davAccount', password:'#davPassword'};
    let config, pending = [], message = '', busy = false, coverBusy = false, coverMessage = '';
    function values() {
      return Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, el(id).value]));
    }
    function dirty() {
      if (!config?.ok || !el('#davFields')) return false;
      return Object.entries(values()).some(([key, value]) => value !== (config[key] || ''));
    }
    function render() {
      const menu = el('#menuBtn');
      if (menu) {
        menu.classList.toggle('muse-pending', pending.length > 0);
        menu.title = pending.length ? '坚果云有 ' + pending.length + ' 个操作包待预览' : '备份与设置';
        menu.setAttribute('aria-label', menu.title);
      }
      if (!el('#davSync')) return;
      el('#davState').textContent = pending.length ? pending.length + ' 个待预览' : config?.configured ? '已配置' : '未配置';
      el('#davStatus').textContent = message || config?.reason || '启动时检查新包，点击同步后预览并确认导入。';
      el('#davSync').disabled = busy;
      const select = el('#davQueue'), selected = select.value;
      select.hidden = pending.length < 2;
      select.disabled = busy;
      select.textContent = '';
      for (const name of pending) select.add(new Option(name, name));
      if (pending.includes(selected)) select.value = selected;
      el('#coverSync').disabled = el('#coverExport').disabled = coverBusy;
      if (coverMessage) el('#coverPackStatus').textContent = coverMessage;
    }
    function fill() {
      if (!el('#davFields')) return;
      if (!config?.ok) {
        el('#davConfigStatus').textContent = config?.error || '正在读取配置…';
        return;
      }
      for (const [key, id] of Object.entries(fields)) el(id).value = config[key] || '';
      el('#davPassword').placeholder = config.configured ? '已设置，留空沿用' : '输入第三方应用密码';
      el('#davClear').hidden = !config.configured;
      el('#davFields').disabled = false;
      el('#davConfigStatus').textContent = config.credentialSource === 'session' ? '应用密码仅在本次运行中有效' : config.reason;
      el('#davFields').dispatchEvent(new Event('input', {bubbles:true}));
    }
    async function configure(action) {
      const box = el('#davFields'), status = el('#davConfigStatus');
      const body = action === 'clear' ? {clearPassword:true} : values();
      box.disabled = true;
      status.textContent = action === 'test' ? '正在测试连接…' : '正在保存…';
      const result = await post(action === 'test' ? 'test' : 'config', body);
      box.disabled = false;
      if (!result.ok) { status.textContent = result.error; return; }
      if (action === 'test') { status.textContent = '连接成功'; return; }
      config = result;
      pending = [];
      message = '';
      if (box === el('#davFields')) {
        fill();
        if (config.credentialSource !== 'session') status.textContent = action === 'clear' ? '应用密码已清除' : '同步设置已保存';
      }
      render();
    }
    function summary(result) {
      const lines = [];
      if (result.receiptsSent) lines.push('已回传 ' + result.receiptsSent + ' 份回执');
      if (result.mirrorUploaded) lines.push('已上传最新镜像');
      if (result.processed) lines.push(result.processed + ' 个包已处理');
      if (result.errors?.length) lines.push(...result.errors);
      return lines.join(' · ');
    }
    function delivered(result, name) {
      if (name) pending = pending.filter(item => item !== name);
      if (result) message = summary(result);
      else if (name) message = '此操作包已处理';
      render();
    }
    async function check(startup = false) {
      if (busy) return;
      if (!startup && dirty()) return toast('请先保存坚果云同步设置', true);
      const button = el('#davSync');
      const checkedConfig = config;
      busy = true;
      message = '正在检查操作包和镜像…';
      render();
      try {
        const result = await post('check', {startup});
        if (checkedConfig !== config) return;
        if (!result.ok) {
          message = result.error;
          if (startup) toast('坚果云同步失败 · ' + message, true);
          else if (!config?.configured && el('#davSettings')) el('#davSettings').open = true;
          return;
        }
        pending = result.pending;
        message = summary(result) || (pending.length ? '点击同步可预览待处理的操作包' : '没有新操作包，镜像已是最新');
        render();
        if (startup) {
          if (result.errors.length) toast(message, true);
          else if (pending.length) toast('坚果云有 ' + pending.length + ' 个新操作包，请在「数据与备份」中同步');
        } else if (pending.length && button === el('#settingsModal.show #davSync') && !button.closest('[hidden]')) {
          await importBundle(button, {name:el('#davQueue').value});
        }
      } finally {
        busy = false;
        render();
      }
    }
    async function startup() {
      config = await api('/api/exchange/config');
      fill();
      render();
      if (config.configured) await check(true);
      else if (!config.ok || config.reason?.includes('失败')) toast(config.error || config.reason, true);
    }
    async function covers(sync) {
      if (coverBusy) return;
      if (sync && dirty()) return toast('请先保存坚果云同步设置', true);
      coverBusy = true;
      coverMessage = sync ? '正在增量上传封面…' : '正在生成 ZIP…';
      render();
      try {
        if (sync) {
          const result = await post('covers');
          if (!result.ok) throw new Error(result.error);
          coverMessage = '上传 ' + result.uploaded + ' 张 · 清单共 ' + result.count + ' 张 · 跳过 ' + result.skipped + ' 部';
        } else {
          const response = await fetch('/api/assistant/covers');
          if (!response.ok) throw new Error((await response.json()).error);
          const link = document.createElement('a');
          link.href = URL.createObjectURL(await response.blob());
          link.download = response.headers.get('Content-Disposition').match(/filename="([^"]+)"/)[1];
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 1000);
          coverMessage = '封面包已生成 · ' + link.download;
        }
      } catch (error) {
        coverMessage = '封面包处理失败 · ' + error.message;
        toast(coverMessage, true);
      } finally {
        coverBusy = false;
        render();
      }
    }
    function bind() {
      fill();
      render();
      el('#davSync').onclick = () => check();
      el('#davSave').onclick = () => configure('save');
      el('#davTest').onclick = () => configure('test');
      el('#davClear').onclick = () => configure('clear');
      el('#coverExport').onclick = () => covers(false);
      el('#coverSync').onclick = () => covers(true);
    }
    return {bind, startup, dirty, delivered};
  }
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {exchange:{html, create}});
})();
