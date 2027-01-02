/* 高清化任务随本机服务运行。只在有活动任务时持续读状态，面板关闭后也能收到完成提醒。 */
(() => {
  const html = `
    <div class="settings-caption"><h4>大图高清化</h4>
      <label class="upscale-sound">完成音效<input id="upscaleSound" type="checkbox" role="switch"></label>
    </div>
    <div id="upscaleProgress" role="status" aria-live="polite" hidden>
      <div class="upscale-heading"><strong id="upscaleStage"></strong><b id="upscalePercent"></b></div>
      <progress id="upscaleBar" aria-label="已处理图片占比" hidden></progress>
      <div class="upscale-line"><span id="upscaleCount"></span><span id="upscaleCurrent"></span></div>
      <section id="upscaleIssueDetails" hidden>
        <p id="upscaleIssueContext"></p><strong id="upscaleIssueLabel"></strong>
        <p id="upscaleReason"></p><p id="upscaleAdvice"></p>
        <button type="button" class="btn btn-sm" id="upscaleCopy">复制错误报告</button>
        <textarea id="upscaleIssueText" aria-label="高清化错误报告全文" readonly hidden></textarea>
      </section>
    </div>
    <p class="tip" id="upscaleStatus" role="status">正在读取组件状态…</p>
    <div class="media-cleanup-actions" id="upscaleTools">
      <button type="button" class="btn btn-sm" id="upscaleInstall">一键安装组件</button>
      <button type="button" class="btn btn-sm" id="upscaleDetect">检测此电脑</button>
      <button type="button" class="btn btn-sm" id="upscaleFolder">选择已有目录</button>
      <button type="button" class="btn btn-sm" id="upscaleRefresh">刷新分组</button>
    </div>
    <fieldset id="upscaleGroups" aria-label="按原图高度分组"></fieldset>
    <p class="tip" id="upscaleExcluded"></p>
    <div class="media-cleanup-actions upscale-actions">
      <label>目标高度 <select id="upscaleHeight"><option>1080</option><option>1440</option><option>2160</option><option>2880</option></select></label>
      <button type="button" class="btn btn-sm btn-primary" id="upscaleStart" disabled>整组高清化</button>
      <button type="button" class="btn btn-sm" id="upscaleCancel" hidden>取消本批</button>
    </div>`;

  const soundKey = 'grdag_upscale_sound';
  let sound = false, audio;
  try { sound = localStorage.getItem(soundKey) === 'true'; } catch { /* 使用静音默认值 */ }

  // 在用户手势中解锁音频输出。完成时只播放一次短促、低音量的提示音。
  function enableAudio() {
    if (!sound || !window.AudioContext) return;
    try {
      audio ??= new AudioContext();
      if (audio.state === 'suspended') audio.resume().catch(() => {});
    } catch { /* 音频设备不可用时仍显示视觉提醒 */ }
  }
  function chime() {
    if (!sound || audio?.state !== 'running') return;
    const tone = audio.createOscillator(), volume = audio.createGain(), now = audio.currentTime;
    tone.frequency.value = 880;
    volume.gain.setValueAtTime(0, now);
    volume.gain.linearRampToValueAtTime(0.065, now + 0.012);
    volume.gain.exponentialRampToValueAtTime(0.0001, now + 0.45);
    tone.connect(volume).connect(audio.destination);
    tone.start(now);
    tone.stop(now + 0.46);
  }

  const stages = {scanning:'核对图片分组', preparing:'准备高清化组件', checking:'检测显卡',
    running:'正在高清化', committing:'正在保存', finished:'高清化完成', failed:'高清化已停止', cancelled:'已取消'};
  function renderProgress(job) {
    const box = el('#upscaleProgress'), bar = el('#upscaleBar');
    const batch = job.operation === 'start';
    const failed = job.phase === 'failed', finished = job.phase === 'finished';
    box.hidden = !job.active && !failed && !(batch && finished);
    if (box.hidden) return;
    box.dataset.phase = job.phase;
    let title = stages[job.phase];
    if (failed && job.current && job.done < job.current) title = '已停在第 ' + job.current + ' 张';
    el('#upscaleStage').textContent = title + (job.target ? ' · ' + job.target + ' px' : '');
    const known = job.total > 0;
    bar.hidden = !known;
    if (known) {
      bar.max = job.total;
      bar.value = job.done;
    }
    el('#upscalePercent').textContent = known ? Math.floor(job.done * 100 / job.total) + '%' : '';
    el('#upscaleCount').textContent = '已处理 ' + job.done + (known ? ' / ' + job.total : '') + ' 张';
    let detail = job.message;
    if (finished || failed) {
      const parts = [];
      if (job.saved != null) parts.push('已保存 ' + job.saved + ' 张', '更新 ' + job.bindings + ' 处绑定');
      if (job.skipped) parts.push('跳过 ' + job.skipped + ' 张');
      detail = parts.join(' · ');
    }
    el('#upscaleCurrent').textContent = detail;
    el('#upscaleIssueDetails').hidden = !failed;
    if (failed && job.report) {
      const {context, label, advice} = ArchiveV2.exchange.reportLines(job.report);
      el('#upscaleIssueContext').textContent = context;
      el('#upscaleIssueLabel').textContent = label;
      el('#upscaleReason').textContent = '原因　' + job.report.reason;
      el('#upscaleAdvice').textContent = advice;
      const field = el('#upscaleIssueText');
      field.hidden = true;
      field.value = ['PEA 图片高清化错误报告', context, label, '原因　' + job.report.reason, advice].join('\n');
    }
  }

  let panel, job, timer, request = 0, pending = false;
  function receive(next, started = false) {
    const watched = started || (job?.active && job.jobId === next.jobId);
    job = next;
    panel?.render();
    if (job.active) {
      timer = setTimeout(poll, 450);
      return;
    }
    if (!watched || job.operation !== 'start') return;
    if (job.phase === 'finished') {
      toast('✓ 高清化完成 · ' + job.target + ' px · 已保存 ' + job.saved + ' 张，更新 ' + job.bindings + ' 处绑定');
      chime();
    } else if (job.phase === 'failed') {
      toast('高清化已停止 · 请在素材管理查看错误报告', true);
    }
    if (job.saved) reloadAll();
    panel?.loadGroups();
  }
  async function poll() {
    clearTimeout(timer);
    const current = ++request;
    const result = await api('/api/upscale/status');
    if (current !== request) return;
    if (!result.ok) {
      if (panel) el('#upscaleStatus').textContent = '暂时无法读取进度，请检查本地服务。';
      if (job?.active) timer = setTimeout(poll, 1500);
      return;
    }
    receive(result);
  }
  async function action(name, body = {}) {
    if (pending) return;
    pending = true;
    clearTimeout(timer);
    ++request;
    panel?.render();
    const result = await api('/api/upscale/' + name, {method:'POST', body});
    pending = false;
    if (!result.ok) {
      toast(result.error || '高清化操作失败', true);
      panel?.render();
      return poll();
    }
    receive(result, name === 'start');
  }

  function bind() {
    const status = el('#upscaleStatus'), groups = el('#upscaleGroups'), height = el('#upscaleHeight');
    const toggle = el('#upscaleSound');
    let catalog, selected, scan = 0;
    const media = el('#settingsPage-media');
    function render() {
      const busy = pending || !!job?.active;
      const group = catalog?.groups.find(row => row.id === selected);
      groups.disabled = height.disabled = busy;
      el('#upscaleStart').hidden = !!job?.active;
      el('#upscaleStart').disabled = busy || !job?.tested || !group?.eligible[height.value];
      el('#upscaleCancel').hidden = !job?.active;
      el('#upscaleCancel').disabled = pending || job?.phase === 'committing';
      el('#upscaleTools').querySelectorAll('button').forEach(button => button.disabled = busy);
      if (!job) return;
      renderProgress(job);
      if (job.active && job.target) height.value = String(job.target);
      if ((job.operation !== 'start' && job.phase === 'finished') || job.phase === 'cancelled') {
        status.textContent = job.message;
      } else {
        status.textContent = job.tested ? '显卡检测通过' : job.present ? '组件已找到，待检测' : '首次使用可安装高清化组件（约 9 MB）';
      }
    }
    async function loadGroups() {
      const current = ++scan;
      const result = await api('/api/upscale/catalog');
      if (panel !== view || current !== scan) return;
      if (!result.ok || !Array.isArray(result.groups)) {
        status.textContent = result.error || '分组读取失败';
        return;
      }
      catalog = result;
      if (!catalog.groups.some(row => row.id === selected && row.count)) {
        selected = catalog.groups.find(row => row.count)?.id || catalog.groups[0]?.id;
      }
      groups.innerHTML = catalog.groups.map(group => `<label>
        <input type="radio" name="upscaleGroup" value="${esc(group.id)}" ${selected === group.id ? 'checked' : ''}>
        <strong>${esc(group.label)}</strong><span>${esc(group.span)} px</span><span>${group.count} 张</span>
        <span>推荐 ${group.recommended} px</span></label>`).join('');
      el('#upscaleExcluded').textContent = Object.entries(catalog.excluded || {}).map(([name, count]) => '未纳入：' + name + ' ' + count).join('，');
      render();
    }
    const view = {render, loadGroups};
    panel = view;
    toggle.checked = sound;
    toggle.onchange = () => {
      sound = toggle.checked;
      try { localStorage.setItem(soundKey, String(sound)); } catch { /* 本次运行仍生效 */ }
      enableAudio();
    };
    groups.onchange = event => { selected = event.target.value; render(); };
    el('#upscaleInstall').onclick = () => action('install');
    el('#upscaleDetect').onclick = () => action('detect');
    el('#upscaleFolder').onclick = async () => {
      if (!window.PEA_DESKTOP) { status.textContent = '选择本机目录需要桌面版'; return; }
      try {
        const chosen = await window.PEA_DESKTOP.action('choose_upscale_folder');
        if (chosen.folder) await action('detect', {folder:chosen.folder});
      } catch { status.textContent = '无法选择目录'; }
    };
    el('#upscaleRefresh').onclick = loadGroups;
    height.onchange = render;
    el('#upscaleStart').onclick = () => {
      const group = catalog?.groups.find(row => row.id === selected);
      if (!group) return;
      enableAudio();
      media.scrollTop = 0;
      const {id, token} = group;
      action('start', {group:id, height:Number(height.value), token});
    };
    el('#upscaleCancel').onclick = () => action('cancel');
    el('#upscaleCopy').onclick = () => ArchiveV2.exchange.copyReport(el('#upscaleIssueText'), toast);
    render();
    if (!pending) poll();
    loadGroups();
    return () => { if (panel === view) panel = null; };
  }
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {upscale:{html, bind}});
})();
