/* 坚果云配置与待处理列表。启动时只检查一次，预览和确认沿用 Muse 的导入流程。 */
(() => {
  const html = `
    <div class="settings-caption"><h4>坚果云账号与连接</h4><span id="davConfigStatus" role="status"></span></div>
    <details class="source-settings" id="davSettings" open>
      <summary>WebDAV 连接设置</summary>
      <fieldset id="davFields" disabled>
        <div class="form-item"><label for="davUrl">WebDAV 地址</label><input id="davUrl" type="url" spellcheck="false"></div>
        <div class="form-item"><label for="davFolder">交换文件夹名</label><input id="davFolder"></div>
        <div class="form-item"><label for="davAccount">账号</label><input id="davAccount" autocomplete="off" spellcheck="false"></div>
        <div class="form-item"><label for="davPassword">第三方应用密码</label><input id="davPassword" type="password" autocomplete="new-password"></div>
        <p class="tip">请在坚果云安全选项中生成第三方应用密码，勿填主密码。保存后，启动检查和同步确认会使用这组配置。</p>
        <div class="media-cleanup-actions">
          <button class="btn btn-sm" id="davTest">测试连接</button>
          <button class="btn btn-sm" id="davSave">保存同步设置</button>
          <button class="btn btn-sm" id="davClear" hidden>清除应用密码</button>
        </div>
      </fieldset>
    </details>`;

  const mainHTML =
    `<div class="exchange-pending-bar" id="davPendingBar" hidden>
      <label for="davQueue">待处理操作包</label>
      <select id="davQueue" class="mini"></select>
    </div>
    <div id="exchangeReview" hidden></div>
    <div id="exchangeTools">
      <div id="museStatus" role="status" hidden></div>
      <section class="exchange-state" aria-labelledby="davState">
        <div><h3 id="davState">待检查</h3><p class="tip" id="davStatus" role="status"></p></div>
        <button class="btn btn-primary" id="davSync">检查并预览</button>
      </section>
      <div class="exchange-main-actions">
        <label class="btn settings-upload">导入操作包<input type="file" id="museFile" accept=".json,application/json"></label>
        <a class="btn" href="/api/assistant/mirror">导出轻量镜像 JSON</a>
        <button class="btn" id="museResult" hidden>下载结果 JSON</button>
        <button class="btn btn-ghost" id="exchangeConfigure">打开账号设置</button>
      </div>
      <p class="tip">镜像含基本资料、经历摘要和已知封面直链，仅用于助手交换。</p>
      <section class="exchange-cover-actions">
        <h3>封面交换</h3>
        <div class="media-cleanup-actions"><button class="btn btn-sm" id="coverExport">导出封面包</button><button class="btn btn-sm" id="coverSync">同步封面到坚果云</button></div>
        <p class="tip" id="coverPackStatus" role="status">ZIP 包含可用缩略图和清单。同步仅上传新增或变化的封面。</p>
      </section>
    </div>
    <section id="exchangeReports" aria-labelledby="reportTitle" hidden>
      <div class="exchange-heading">
        <h3 id="reportTitle">待处理错误报告</h3>
        <button class="btn btn-sm" id="copyReport">复制整份报告</button>
      </div>
      <p id="reportNotice" class="exchange-warning" role="status" hidden></p>
      <textarea id="reportText" aria-label="错误报告全文" readonly hidden></textarea>
      <div id="reportItems"></div>
    </section>`;

  function reportLines(item) {
    const context = item.time + ' · PEA ' + item.version + ' · 批次 ' + item.batch + ' · 回执 ' + item.receipt;
    const label = '【' + item.category + '】' + item.title + ' · ' + item.record + ' · ' + item.operation;
    const advice = '处理方　' + item.owner + '｜下一步　' + item.suggestion;
    return {context, label, advice};
  }

  async function copyReport(field, toast) {
    try {
      await navigator.clipboard.writeText(field.value);
      toast('错误报告已复制');
    } catch {
      field.hidden = false;
      field.select();
      toast('剪贴板不可用，已全选报告，请手动复制', true);
    }
  }

  function create({api, el, esc, toast, importBundle, importMuse, cancelPreview, openModal, closeModal, openSettings}) {
    const post = (action, body = {}) => api('/api/exchange/' + action, {method:'POST', body});
    const fields = {url:'#davUrl', folder:'#davFolder', account:'#davAccount', password:'#davPassword'};
    let config, pending = [], message = '', busy = false, coverBusy = false, coverMessage = '', mounted = false;

    let dismissed = false, applying = false;

    let reportRequest = 0;
    function renderReports({items, saved}) {
      const report = el('#exchangeReports'), notice = el('#reportNotice');
      report.hidden = !items.length && saved;
      el('#reportTitle').textContent = '待处理错误报告 · ' + items.length + ' 项';
      el('#copyReport').disabled = !items.length;
      notice.hidden = saved;
      notice.textContent = saved ? '' : '本地报告文件读写失败，当前记录仅在本次运行可用，请先复制。';
      const lines = ['PEA 同步与导入错误报告 · ' + items.length + ' 项'];
      const sections = [];
      for (const [heading, cover] of [['记录与同步', false], ['封面待补', true]]) {
        const rows = items.filter(item => item.cover === cover);
        if (!rows.length) continue;
        const title = '【' + heading + ' · ' + rows.length + ' 项】';
        lines.push('', title);
        sections.push('<h4>' + title + '</h4>');
        let lastContext;
        for (const item of rows) {
          const {context, label, advice} = reportLines(item);
          if (context !== lastContext) {
            lines.push(context);
            sections.push('<p class="tip">' + esc(context) + '</p>');
            lastContext = context;
          }
          lines.push(label, '原因　' + item.reason, advice);
          sections.push('<article class="exchange-issue"><strong>' + esc(label) + '</strong>' +
            '<p>' + esc(item.reason) + '</p><p>' + esc(advice) + '</p>' +
            '<button class="btn btn-sm btn-ghost" data-resolve="' + esc(item.id) + '">标记已处理</button></article>');
        }
      }
      el('#reportItems').innerHTML = sections.join('');
      el('#reportText').hidden = true;
      el('#reportText').value = lines.join('\n');
    }
    async function refreshReports() {
      const request = ++reportRequest;
      const result = await api('/api/exchange/reports');
      if (request !== reportRequest) return;
      if (result.ok) renderReports(result);
      else toast('待处理报告读取失败，请重新打开同步查看', true);
    }
    async function fileError(message) {
      toast(message, true);
      await post('file-error');
      await refreshReports();
    }
    function values() {
      return Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, el(id)?.value || '']));
    }
    function dirty() {
      if (!config?.ok || !el('#settingsModal.show #davFields')) return false;
      return Object.entries(values()).some(([key, value]) => value !== (config[key] || ''));
    }
    function render() {
      const entry = el('#syncEntryBtn'), badge = el('#syncEntryBadge');
      if (entry && badge) {
        entry.classList.toggle('has-pending', pending.length > 0);
        badge.hidden = !pending.length;
        badge.textContent = pending.length > 99 ? '99+' : String(pending.length);
        entry.title = pending.length ? '坚果云有 ' + pending.length + ' 个待处理操作包' : '打开坚果云同步';
        entry.setAttribute('aria-label', entry.title);
      }
      const state = el('#davState'), status = el('#davStatus'), button = el('#davSync');
      if (state) {
        const empty = config?.configured ? '已配置坚果云' : '尚未配置坚果云';
        state.textContent = pending.length ? pending.length + ' 个待处理操作包' : empty;
      }
      if (status) status.textContent = message || config?.reason || '启动时自动检查一次，也可以手动导入操作包。';
      if (button) button.disabled = busy || !config?.configured;
      if (el('#museFile')) el('#museFile').disabled = busy || applying || !config;
      const bar = el('#davPendingBar'), select = el('#davQueue');
      if (bar && select) {
        bar.hidden = pending.length < 2;
        select.disabled = busy || applying;
        const selected = select.value;
        select.textContent = '';
        for (const name of pending) select.add(new Option(name, name));
        if (pending.includes(selected)) select.value = selected;
      }
      const exportButton = el('#coverExport'), syncButton = el('#coverSync');
      if (exportButton) exportButton.disabled = coverBusy;
      if (syncButton) syncButton.disabled = coverBusy;
      if (coverMessage && el('#coverPackStatus')) el('#coverPackStatus').textContent = coverMessage;
    }
    function fill() {
      const box = el('#davFields');
      if (!box) return;
      const status = el('#davConfigStatus');
      if (!config?.ok) {
        if (status) status.textContent = config?.error || '正在读取配置…';
        return;
      }
      for (const [key, id] of Object.entries(fields)) {
        const input = el(id);
        if (input) input.value = config[key] || '';
      }
      const password = el('#davPassword');
      if (password) password.placeholder = config.configured ? '已设置，留空沿用' : '输入第三方应用密码';
      const clear = el('#davClear');
      if (clear) clear.hidden = !config.configured;
      box.disabled = false;
      box.dispatchEvent?.(new Event('input', {bubbles:true}));
      if (status) status.textContent = config.credentialSource === 'session' ? '应用密码仅在本次运行中有效' : (config.reason || '');
    }
    function setView(title, subtitle) {
      const reviewing = Boolean(title);
      el('#exchangeTitle').textContent = title || '坚果云同步';
      el('#exchangeSubtitle').textContent = subtitle || '检查操作包、交换镜像和封面';
      el('#exchangeReview').hidden = el('#exchangeBack').hidden = !reviewing;
      el('#exchangeTools').hidden = reviewing;
      el('#exchangeClose2').textContent = reviewing ? '暂缓' : '关闭';
      el('#exchangeApply').hidden = true;
      el('#exchangeBody').scrollTop = 0;
      if (!reviewing) el('#exchangeReview').replaceChildren();
    }
    function setApplying(value) {
      applying = value;
      el('#museFile').disabled = busy || value;
      el('#exchangeReview').inert = value;
      for (const id of ['#exchangeBack', '#exchangeClose', '#exchangeClose2', '#exchangeApply', '#davQueue']) {
        el(id).disabled = value;
      }
    }
    function back() {
      if (applying) return;
      cancelPreview();
      setView();
    }
    function close() {
      if (applying) return;
      dismissed = true;
      back();
      closeModal();
      el('#museStatus').hidden = el('#museResult').hidden = true;
      el('#museResult').onclick = null;
    }
    function previewSelected() {
      if (pending.length) return importBundle({name:el('#davQueue').value || pending[0]});
    }
    function mount() {
      if (mounted) return;
      const body = el('#exchangeBody');
      if (!body) return;
      body.innerHTML = mainHTML;
      mounted = true;
      el('#exchangeClose').onclick = el('#exchangeClose2').onclick = close;
      el('#exchangeBack').onclick = back;
      el('#exchangeModal').onclick = event => { if (event.target.id === 'exchangeModal') close(); };
      el('#syncEntryBtn').onclick = open;
      el('#davSync').onclick = () => check(false);
      el('#davQueue').onchange = previewSelected;
      el('#museFile').onchange = importMuse;
      el('#copyReport').onclick = () => copyReport(el('#reportText'), toast);
      el('#reportItems').onclick = async event => {
        const button = event.target.closest('[data-resolve]');
        if (!button || button.disabled) return;
        button.disabled = true;
        const result = await post('resolve', {id:button.dataset.resolve});
        if (!result.ok) toast('标记失败，请重试', true);
        await refreshReports();
      };
      el('#exchangeConfigure').onclick = () => { close(); openSettings(); };
      el('#coverExport')?.addEventListener('click', () => covers(false));
      el('#coverSync')?.addEventListener('click', () => covers(true));
      render();
    }
    async function configure(action) {
      const box = el('#davFields'), status = el('#davConfigStatus');
      if (!box || !status) return;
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
      fill();
      if (config.credentialSource !== 'session') status.textContent = action === 'clear' ? '应用密码已清除' : '同步设置已保存';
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
      refreshReports();
    }
    async function check(startup = false) {
      mount();
      if (busy) return;
      if (!startup && dirty()) return toast('请先保存坚果云同步设置', true);
      if (!config?.configured) {
        message = '请先在设置中保存坚果云账号和第三方应用密码';
        render();
        return;
      }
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
          return;
        }
        pending = Array.isArray(result.pending) ? result.pending : [];
        message = summary(result) || (pending.length ? '请选择一个操作包查看入库预览' : '没有新操作包，镜像已是最新');
        render();
        if (pending.length && !dismissed) {
          if (startup && !openModal()) return toast('坚果云有新操作包，请从顶栏同步查看');
          // 目录检查在此结束。关闭后立即重开时，旧预览响应由 importBundle 丢弃。
          if (el('#exchangeModal.show')) return previewSelected();
        } else if (startup && result.errors?.length) {
          toast(message, true);
        }
      } finally {
        busy = false;
        render();
        refreshReports();
      }
    }
    async function startup() {
      mount();
      refreshReports();
      config = await api('/api/exchange/config');
      fill();
      render();
      if (config.configured) await check(true);
      else if (!config.ok || config.reason?.includes('失败')) toast(config.error || config.reason, true);
    }
    async function open() {
      mount();
      if (!openModal()) return;
      dismissed = false;
      refreshReports();
      render();
      if (busy) return;
      if (pending.length) await previewSelected();
      else if (config?.configured) await check(false);
    }
    async function covers(sync) {
      mount();
      if (coverBusy) return;
      if (sync && dirty()) return toast('请先保存坚果云同步设置', true);
      if (sync && !config?.configured) return toast('请先配置坚果云同步', true);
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
        refreshReports();
      }
    }
    function bind() {
      mount();
      fill();
      render();
      el('#davSave')?.addEventListener('click', () => configure('save'));
      el('#davTest')?.addEventListener('click', () => configure('test'));
      el('#davClear')?.addEventListener('click', () => configure('clear'));
    }
    return {bind, startup, dirty, delivered, close, setView, setApplying, refreshReports, fileError};
  }
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {exchange:{html, create, reportLines, copyReport}});
})();
