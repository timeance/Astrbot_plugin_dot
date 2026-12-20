const tabs = ['连接与账号', '渠道与同步', '收件箱与诊断'];
const themes = { host: '跟随宿主', dark: '深色', light: '浅色' };
const modes = { assistant_only: '仅 Dot', full: '完整同步' };
const triggers = { direct: '直通', prefix: '前缀' };
const platformNames = { weixin_oc: '微信', aiocqhttp: 'QQ（OneBot v11）', lark: '飞书',
  qq_official: 'QQ 官方机器人（WebSocket）', qq_official_webhook: 'QQ 官方机器人（Webhook）' };
const fullNotice = '完整同步将显示本人今后从其他端发出的输入，不补抄历史。';
const risk = '这条消息可能已发出。请先核对聊天记录，重复发送可能产生两条消息';
const date = t => t ? new Date(t * 1000).toLocaleString('zh-CN', { hour12: false }) : '暂无记录';
const target = c => `${c.platform_id} · ${c.sender}`;
const attr = (el, name, value) => el.setAttribute(name, String(value));
function node(tag, text, className = '') {
  const el = document.createElement(tag);
  el.className = className;
  if (text != null) el.textContent = text;
  return el;
}
function group(tag, className, ...children) {
  const el = node(tag, null, className);
  el.append(...children.filter(Boolean));
  return el;
}
const line = (...children) => group('div', 'line', ...children);
const section = (title, ...children) => group('section', '', node('h2', title), ...children);
const text = value => node('p', value);
const note = value => node('p', value, 'note');
const label = (name, control) => group('label', '', node('span', name, 'label'), control);
function button(name, action, style = '', reason = '') {
  const el = node('button', name, style);
  el.type = 'button';
  el.onclick = action;
  el.disabled = !!reason;
  el.title = reason;
  return el;
}
function select(options, value) {
  const el = node('select');
  for (const [key, name] of Object.entries(options)) {
    const option = node('option', name);
    option.value = key;
    el.append(option);
  }
  el.value = String(value);
  return el;
}
function input(value = '', type = 'text') {
  const el = node('input');
  el.type = type;
  el.autocomplete = 'off';
  el.value = value;
  return el;
}
function denied(error) {
  return [401,403].includes(error?.response?.status ?? error?.status) ||
    /401|403|denied|forbidden|unauthorized/i.test(String(error?.code) + String(error?.message ?? error));
}
const results = { manual: '附件暂不可用，仍需人工处理', sent_called: '平台接口已返回，不代表已送达', uncertain: '结果未知，请先核对聊天记录',
  failed_frozen: '渠道已冻结，请重新核对绑定', unavailable: '暂时无法投递，查看诊断', deleted: '已删除' };

export function mount(bridge) {
  const page = document.getElementById('page'), dialog = document.getElementById('review');
  let tab = 0, busy = false, dirty = false, forbidden = false, timer, pollTimer, device, pairing, theme = 'host';
  function applyTheme(context = bridge.getContext?.()) {
    const root = document.documentElement;
    root?.setAttribute('data-theme-mode', theme);
    root?.setAttribute('data-theme', theme === 'host' ? (context?.isDark === false ? 'light' : 'dark') : theme);
  }
  bridge.onContext?.(applyTheme);
  let status, channels, inbox, interactions, events, offset, notice = '', failure = false;
  let filterChannel = '', filterState = '';
  const now = () => (Date.now() - offset) / 1000;
  const post = (path, body = {}) => bridge.apiPost(path, body);
  const refresh = () => run();
  window.addEventListener('beforeunload', event => {
    if (dirty || busy && dialog.open) { event.preventDefault(); event.returnValue = ''; }
  });
  function close() {
    dirty = false;
    if (dialog.open) dialog.close();
    dialog.replaceChildren();
  }
  function cancel() {
    if (!busy && (!dirty || window.confirm('放弃未保存的更改？'))) close();
  }
  dialog.oncancel = event => { event.preventDefault(); cancel(); };
  function refuse() {
    forbidden = true;
    clearTimeout(timer);
    clearTimeout(pollTimer);
    close();
    status = channels = inbox = interactions = events = device = pairing = null;
    page.replaceChildren(text('无权访问此页面。'), button('返回', () => history.back()));
  }
  async function load() {
    await bridge.ready();
    const start = Date.now();
    const s = await bridge.apiGet('status');
    theme = Object.hasOwn(themes, s.theme) ? s.theme : 'host';
    applyTheme();
    const c = tab === 1 ? await bridge.apiGet('channels') : null;
    let box, open, log;
    if (tab === 2) {
      box = await bridge.apiGet('inbox');
      open = await bridge.apiGet('interactions');
      log = await bridge.apiGet('diagnostics');
    }
    offset = start - s.now * 1000;
    status = s; channels = c; inbox = box; interactions = open; events = log?.events;
    if (s.device !== 'pending') device = null;
    if (c && (c.challenge?.id !== pairing?.id || c.challenge?.state !== 'open')) pairing = null;
  }
  async function run(action, editor) {
    if (busy || forbidden) return;
    busy = true;
    failure = false;
    notice = '';
    page.inert = true;
    attr(page, 'aria-busy', true);
    const progress = node('p', action ? '正在提交…' : '正在读取…');
    attr(progress, 'role', 'status');
    page.prepend(progress);
    if (editor) editor.saving(true);
    let saved = false;
    try {
      if (action) {
        try {
          notice = await action() || '操作完成';
          saved = true;
          close();
        } catch (err) {
          if (denied(err)) throw err;
          failure = true;
          const code = err?.response?.data?.error || err?.data?.error || '';
          const tag = /^[a-z0-9_]+$/i.test(code) ? `（${code}）` : '';
          notice = /save_conflict|409/.test(String(err?.message ?? err)) && !tag ? '保存冲突，请核对实际生效值。' :
            `操作未确认${tag}，请核对实际状态。投递结果不明时请先检查聊天记录。`;
        }
      }
      await load();
      render();
      if (editor && !saved) editor.error(notice);
    } catch (err) {
      if (denied(err)) return refuse();
      clearTimeout(timer);
      clearTimeout(pollTimer);
      device = pairing = null;
      const message = saved ? '操作已提交，未能读取最新状态。请刷新核对。' : '无法读取实际状态，请检查连接。';
      page.replaceChildren(text(message), button('重新加载', refresh));
      if (editor && !saved) editor.error(message, true);
    } finally {
      busy = false;
      page.inert = false;
      attr(page, 'aria-busy', false);
      if (editor && dialog.open) editor.saving(false);
      if (!dialog.open && action) document.getElementById('notice')?.focus();
    }
  }
  // Keep the original controls mounted on failure, never echo server exception text.
  function edit(title, fields, action, actual, submit = '保存', hint = '') {
    const heading = node('h3', title);
    heading.id = 'question';
    const live = text(''), error = node('p', '', 'error');
    if (actual) live.textContent = '当前生效：' + actual();
    attr(error, 'role', 'alert');
    const back = button('取消', cancel), save = button(submit, null, 'primary');
    save.type = 'submit';
    const form = group('form', '', heading, ...fields, live, error, line(back, save));
    const editor = {
      saving(value) {
        form.inert = value;
        save.disabled = value;
        save.textContent = value ? '保存中…' : (error.textContent ? '重试' : submit);
        if (!value) back.focus();
      },
      error(message, offline = false) {
        error.textContent = message + hint;
        live.textContent = actual && !offline ? '当前生效：' + actual() : '';
      }
    };
    form.oninput = () => { dirty = true; };
    form.onsubmit = event => { event.preventDefault(); return run(action, editor); };
    dialog.replaceChildren(form);
    dialog.showModal();
    back.focus();
  }
  function confirm(title, description, path, body, report) {
    edit(title, [note(description)], async () => {
      const result = await post(path, body);
      return report ? report(result) : '操作完成';
    }, null, '确认');
  }
  function copy(value, done = '已复制') {
    const out = node('output', value), feedback = text('');
    async function write() {
      try {
        if (navigator?.clipboard?.writeText) { await navigator.clipboard.writeText(value); return true; }
      } catch {}
      try {
        if (document.body && typeof document.execCommand === 'function') {
          const area = node('textarea');
          area.value = value;
          area.readOnly = true;
          area.style = 'position:fixed;top:-9999px;left:-9999px;opacity:0';
          document.body.append(area);
          area.focus?.();
          area.select?.();
          area.setSelectionRange?.(0, value.length);
          const ok = document.execCommand('copy');
          try { area.remove?.(); } catch {}
          if (ok) return true;
        }
      } catch {}
      return false;
    }
    return line(out, button('复制', async () => {
      if (await write()) { feedback.textContent = done; return; }
      try {
        const range = document.createRange?.(), sel = window.getSelection?.();
        if (range && sel) { range.selectNodeContents(out); sel.removeAllRanges(); sel.addRange(range); }
      } catch {}
      feedback.textContent = '请按 Ctrl+C 复制，完成后点击「检查授权」';
    }), feedback);
  }
  function account(panel) {
    const s = status;
    const blocked = s.blocked || s.credential !== 'ready' ? '请先核实账号授权' : !s.room_id ? '请先选择 Dot' :
      s.confirm_required ? '请先重新绑定渠道' : !s.channel_count ? '请在「渠道与同步」绑定本人私聊' : '';
    const toggle = input('', 'checkbox');
    attr(toggle, 'role', 'switch');
    toggle.checked = s.relay_enabled;
    toggle.disabled = !s.relay_enabled && !!blocked;
    toggle.onchange = () => {
      const value = toggle.checked;
      toggle.checked = !value;
      const apply = async () => { await post('relay', { relay_enabled: value }); return '已保存转发设置'; };
      if (value) return edit('开启转发', [note(`${s.room_name || s.room_id} · ${s.channel_count} 个绑定渠道，默认${modes[s.sync_mode]}。请先核对各渠道的实际同步范围。`)],
        apply, () => status.relay_enabled ? '开启' : '关闭', '确认开启');
      return run(apply).then(() => {
        if (failure && status && !forbidden && document.getElementById('notice')) {
          edit('转发设置未保存', [text(notice), text('拟设置：' + (value ? '开启' : '关闭'))], apply,
            () => status.relay_enabled ? '开启' : '关闭', '重试');
        }
      });
    };
    const relayLabel = !s.relay_enabled ? '启用转发' : s.listening && !s.paused && !s.blocked ? '转发已开启' :
      s.paused ? '转发配置已启用 · 已暂停' : '转发配置已启用 · 未监听';
    const relay = section('消息转发', line(group('label', 'line lead', toggle, text(relayLabel)),
      s.relay_enabled && button(s.paused ? '恢复' : '暂停', () => run(async () => {
        await post(s.paused ? 'resume' : 'pause');
      }), '', s.paused ? blocked : '')), blocked && text(blocked));
    const identity = section('账号与 Dot', text('账号 · ' + (s.account || '未登录')),
      text('当前 Dot · ' + (s.room_name || s.room_id || '未选择')));
    if (s.account) identity.append(line(button(s.room_id ? '切换 Dot' : '选择 Dot', chooseRoom, 'primary',
      s.credential !== 'ready' || s.blocked ? '请先核实授权' : ''), button('退出账号', () => confirm('退出账号',
      `关闭转发并清除本地授权，解绑所有渠道，冻结当前 ${s.pending} 段。上游授权需在 ChatGPT 中另行撤销。`,
      'logout', { session: s.session, confirm: true }), 'danger')));
    if (!s.account || s.credential !== 'ready' || s.blocked || s.device === 'pending') {
      identity.append(note('非官方连接，协议可能变更或中断，授权范围可能超出所选房间。只在本人设备上授权，勿分享设备码。可在 ChatGPT 账号安全设置检查并撤销授权。'));
      if (s.device !== 'idle') identity.append(text('设备授权 · ' + ({ pending: '等待确认', expired: '已过期',
        cancelled: '已取消', failed: '失败', authorized: '已授权' }[s.device] || '请核对状态')));
      if (device && device.until > Date.now()) {
        const url = 'https://auth.openai.com/codex/device';
        const link = node('a', url);
        link.href = url; link.target = '_blank'; link.rel = 'noreferrer noopener';
        identity.append(copy(device.code, '已复制，完成授权后请点「检查授权」（每 30 秒自动检查）'),
          text('有效至 ' + date(device.until / 1000) + ' · 超时自动停止检查'), link);
      }
      if (s.device === 'pending') identity.append(line(button('检查授权', checkDevice),
        button('取消授权', () => run(async () => { device = null; await post('device/cancel'); }))));
      identity.append(button(s.device === 'idle' ? '获取设备码' : '重新申请设备码', () => run(async () => {
        device = null;
        const start = Date.now(), result = await post('device/start');
        if (result.state === 'pending') device = { code: result.user_code, until: start + result.expires_in * 1000, nextPoll: Date.now() + 30000 };
        return '请核对授权状态';
      }), 'primary'));
    }
    panel.append(relay, identity, section('网络代理', text('当前生效 · ' + (s.proxy_url || '直连')),
      line(button('配置代理', proxyEditor, 'primary'), s.proxy_url && button('清除代理', () =>
        confirm('清除代理', '将重建连接并改为直连。', 'proxy', { proxy_url: '' })))),
      section('同步记录', text(`最近同步 · ${date(s.last_sync)}`), text(`待处理 ${s.pending} 段 · 上次切换冻结 ${s.frozen_count} 段`)));
  }
  function proxyEditor() {
    const field = input('', 'text');
    field.placeholder = '协议://主机:端口';
    field.maxLength = 2048;
    field.autocomplete = 'off';
    edit('配置代理', [label('代理地址', field), text('HTTP、HTTPS、SOCKS5 或 SOCKS5H，必须指定端口。留空直连，保存后重建连接。')], async () => {
      const value = field.value;
      if (value && !/^(https?|socks5h?):\/\/[^\s/?#]+:\d+\/?$/i.test(value)) throw new Error();
      await post('proxy', { proxy_url: value });
    }, () => status.proxy_url || '直连', '保存', ' 请检查代理协议、主机、端口与认证格式。');
  }
  function roomNotice(result) {
    const d = result.discovery;
    const summary = [];
    if (d?.missing_room) summary.push(`${d.missing_room} 项缺少房间 ID`);
    if (d?.invalid) summary.push(`${d.invalid} 项房间或成员信息无效`);
    if (d?.has_more) summary.push('上游返回的列表不完整');
    if (result.rooms.length && result.rooms.every(r => r.id === status.room_id)) summary.push('仅找到当前绑定的 Dot');
    else if (d?.primary) summary.push('已核实主 Dot，请确认选择');
    if (summary.length) return (d ? `列表返回 ${d.total} 项，` : '') + summary.join('，') + '。';
    if (!result.rooms.length) return '未找到可用的 Dot，请核对当前账号、工作区和主对话后重试。';
    return '请选择 Dot 并确认。';
  }
  async function chooseRoom() {
    let result;
    await run(async () => {
      try {
        result = await post('rooms');
      } catch (err) {
        if (denied(err)) throw err;
        failure = true;
        return '读取 Dot 失败，请查看「收件箱与诊断」后重试。';
      }
      return roomNotice(result);
    });
    showRooms(result);
  }
  function showRooms(result) {
    if (failure || forbidden || !document.getElementById('notice')) return;
    const rooms = result?.rooms?.filter(r => r.id !== status.room_id);
    if (!rooms?.length) return;
    const s = status, choice = select(Object.fromEntries(rooms.map(r => [r.id, r.name + ' · ' + r.id])), rooms[0].id);
    edit('选择 Dot', [note(roomNotice(result)), label('目标 Dot', choice), s.room_id && note(`将暂停转发并冻结旧队列（当前 ${s.pending} 段），取消附件等待和未决交互。重新绑定渠道后自动开启转发。`)], async () => {
      const result = await (s.room_id ? post('switch', { room_id: choice.value, previous_room: s.room_id, confirm: true }) :
        post('select', { room_id: choice.value }));
      return `已选择 Dot，冻结 ${result.frozen_count} 段`;
    }, () => status.room_name || status.room_id || '未选择', '确认选择');
  }
  const style = value => value ? '[我] 前缀' : '原文';
  const limits = d => `${d.catchup_hours} 小时内最多 ${d.catchup_count} 条，保留 ${d.retention_days} 天`;
  function settings(c) {
    const mode = c.sync_mode === 'inherit' ? status.sync_mode : c.sync_mode;
    return `${triggers[c.mode]}${c.mode === 'prefix' ? ' ' + c.prefixes.join('、') : ''} · ${c.sync_mode === 'inherit' ? '继承：' : ''}${modes[mode]} · ${style(c.label_self)} · ${limits(c)}`;
  }
  function configure(c) {
    const d = c || status.defaults, fields = [], numbers = {};
    const mode = select(triggers, d.mode), prefixes = input(d.prefixes?.join(' '));
    const sync = select({ inherit: '跟随全局', ...modes }, d.sync_mode);
    const self = select({ yes: '[我] 前缀', no: '原文' }, d.label_self ? 'yes' : 'no');
    if (c) {
      const toggle = () => { prefixes.disabled = mode.value !== 'prefix'; };
      mode.onchange = toggle;
      toggle();
      fields.push(label('上行触发', mode), label('前缀（仅前缀模式可编辑，以空格分隔）', prefixes),
        label('出站同步', sync), label('本人消息', self), note(fullNotice));
    } else fields.push(note('应用到现有和新增渠道，覆盖各渠道补发参数。缩短保留期会清理到期内容，延长不会恢复已清理内容。'));
    for (const [key, name, max] of [['catchup_hours','自动补发时长（小时）',8760], ['catchup_count','条数上限',1000], ['retention_days','收件箱保留天数',365]]) {
      const field = input(d[key], 'number');
      field.min = 1; field.max = max; field.required = true;
      fields.push(label(`${name} · 1 至 ${max}`, field));
      numbers[key] = field;
    }
    edit(c ? target(c) : '补发与保留', fields, async () => {
      const values = Object.fromEntries(Object.entries(numbers).map(([key, field]) => [key, Number(field.value)]));
      if (c) {
        values.mode = mode.value;
        if (mode.value === 'prefix') values.prefixes = prefixes.value.trim().split(/\s+/);
        values.sync_mode = sync.value;
        values.label_self = self.value === 'yes';
        await post('channels/update', { id: c.id, settings: values });
      } else await post('defaults', { settings: values, confirm: true });
    }, () => {
      if (!c) return limits(status.defaults);
      const current = channels.channels.find(row => row.id === c.id);
      return current ? settings(current) : '已解绑';
    }, '保存', ' 请检查数值范围及前缀（最多 12 个，每个不超过 32 字符，不能为 /dot）。');
  }
  function channelPage(panel) {
    const s = status, challenge = channels.challenge;
    const global = section('全局同步', line(text('出站默认 · ' + modes[s.sync_mode]), button('修改策略', () => {
      const field = select(modes, s.sync_mode);
      edit('默认同步策略', [label('出站同步', field), note(fullNotice)], async () => {
        await post('sync', { sync_mode: field.value });
      }, () => modes[status.sync_mode]);
    })), line(text('本人消息 · ' + style(s.defaults.label_self)), button('修改展示', () => {
      const field = select({ yes: '[我] 前缀', no: '原文' }, s.defaults.label_self ? 'yes' : 'no');
      edit('本人消息', [label('显示为', field), note('覆盖现有渠道的本人消息样式，也用于新增渠道。')], async () => {
        await post('defaults', { settings: { label_self: field.value === 'yes' }, confirm: true });
      }, () => style(status.defaults.label_self));
    })), s.sync_mode === 'full' && note(fullNotice));
    const list = section('已绑定渠道');
    if (!channels.channels.length) list.append(text('还没有绑定私聊'));
    for (const c of channels.channels) {
      const reason = c.state !== 'active' ? '已冻结，请重新配对' : !s.listening ? '监听运行后可测试发送' : '';
      list.append(group('article', '', node('h3', target(c)), text(`${platformNames[c.adapter] || c.adapter} · ${c.state === 'active' ? '已绑定' : '已冻结'}`),
        text('实际生效 · ' + settings(c)), c.hint && note(c.hint), reason && text(reason),
        line(button('编辑', () => configure(c)), button('测试发送', () => confirm('测试发送',
          `仅向 ${target(c)} 发送一条渠道测试消息。`, 'channels/test', { id: c.id, confirm: true }, r => results[r.state]), '', reason),
          button('解绑', () => confirm('解绑渠道', `${target(c)} 将停止收发，待发件被冻结，附件等待和交互失效。`,
            'channels/remove', { id: c.id, confirm: true }, r => `已解绑，冻结 ${r.frozen_count} 段`), 'danger'))));
    }
    const pair = section('添加私聊绑定');
    if (challenge && challenge.expires > now()) {
      pair.append(text(`平台实例 · ${challenge.platform_id}，有效至 ${date(challenge.expires)}`));
      if (challenge.state === 'review') {
        const action = '确认绑定并开启转发';
        const pause = s.relay_enabled && !s.paused ? '绑定期间会短暂停止监听。' : '';
        pair.append(note('请核对本人身份 · ' + target(challenge)), button(action, () => edit('确认本人私聊', [
          text(`${target(challenge)} 将绑定至 ${s.room_name || s.room_id}，默认同步策略：${modes[s.sync_mode]}。`),
          note(`${pause}绑定成功后自动开启所有有效渠道的转发并解除暂停。同实例旧绑定将退役，待发件将冻结。`),
          ...(s.sync_mode === 'full' ? [note(fullNotice)] : [])
        ], async () => {
          const result = await post('pair/confirm', { id: challenge.id, review: challenge.review, enable_relay: true });
          if (!result.relay_enabled || result.relay_error) {
            failure = true;
            return '绑定已完成，转发设置未能确认。请在「连接与账号」核对转发开关，无需重新配对。';
          }
          return '已绑定，转发开关已开启。';
        }, null, action), 'primary'));
      } else {
        pair.append(text('仅在本人私聊发送配对指令，再刷新核对身份。'),
          pairing ? copy(pairing.command) : text('本页不再显示配对码。可取消后重新申请。'), button('刷新配对', refresh),
          text('若机器人回复普通聊天或刷新后仍在等待，请检查该私聊使用的「配置文件 → 插件 → 可用插件」是否包含 astrbot_plugin_dot。'));
      }
      pair.append(button('取消配对', () => run(async () => { await post('pair/cancel', { id: challenge.id }); })));
    } else {
      pair.append(button('绑定渠道', pairEditor, 'primary', s.room_id ? '' : '请先选择 Dot'));
    }
    if (!s.room_id) pair.append(text('请先选择 Dot'));
    panel.append(global, list, pair, section('补发与保留', text(limits(s.defaults)), button('修改补发参数', () => configure())));
  }
  function pairEditor() {
    const platforms = channels.platforms || [];
    const fields = [], field = input();
    field.maxLength = 256;
    field.required = true;
    field.pattern = '[^:]+';
    field.placeholder = '填写 /sid 返回的机器人 ID';
    const manual = group('div', '', label('机器人 ID（平台实例 ID）', field));
    let picker;
    if (platforms.length) {
      picker = select({ '': '请选择机器人' }, '');
      const options = platforms.map(p => [p.platform_id, `${platformNames[p.adapter]} · ${p.platform_id}`]);
      for (const [id, title] of [...options, [':manual', '手动输入机器人 ID']]) {
        const option = node('option', title);
        option.value = id;
        picker.append(option);
      }
      picker.required = true;
      picker.onchange = () => {
        manual.hidden = field.disabled = picker.value !== ':manual';
      };
      picker.onchange();
      fields.push(label('机器人（平台实例 ID）', picker));
    } else {
      fields.push(note('未找到可配对的机器人。请检查 AstrBot「机器人」中的连接状态，或手动输入。'));
    }
    fields.push(manual, text('私聊机器人发送 /sid，核对「机器人 ID」，不要填写 UID 或完整 UMO。'),
      text('发起配对后，5 分钟内用本人账号将配对指令私发给该机器人。'));
    edit('绑定渠道', fields, async () => {
      const id = field.disabled ? picker.value : field.value.trim();
      pairing = await post('pair/start', { platform_id: id });
    }, () => channels.challenge?.platform_id || '未配对', '发起配对', ' 请核对机器人 ID 和连接状态。');
  }
  function inboxPage(panel) {
    const items = inbox.items.filter(i => i.expires > now());
    const options = Object.fromEntries(items.map(i => [i.platform_id, target(i)]));
    if (!Object.hasOwn(options, filterChannel)) filterChannel = '';
    const channel = select({ '': '全部渠道', ...options }, filterChannel);
    const state = select({ '': '全部状态', manual: '超限待补发', uncertain: '结果未知' }, filterState);
    const list = group('div', 'stack');
    panel.append(section('收件箱', line(label('渠道', channel), label('状态', state)), list));
    const reason = status.listening ? '' : '监听运行后可补发或刷新交互';
    function filter() {
      filterChannel = channel.value; filterState = state.value;
      const visible = items.filter(i => (!filterChannel || i.platform_id === filterChannel) && (!filterState || i.state === filterState));
      const selected = new Set();
      list.replaceChildren();
      if (reason) list.append(text(reason));
      if (!visible.length) list.append(text(items.length ? '没有匹配的消息，请调整筛选条件。' : '没有超限或结果未知的消息，可刷新状态查看新记录。'));
      const bulk = line();
      list.append(bulk);
      function update() {
        bulk.replaceChildren();
        if (!selected.size) return;
        const ids = [...selected];
        const targets = [...new Set(visible.filter(i => selected.has(i.id)).map(target))].join('、');
        const batch = action => confirm(action === 'delete' ? '批量删除' : '批量补发',
          `${targets} · 仅处理所选 ${ids.length} 段超限消息，删除不可恢复，补发不重跑 Dot。`,
          'inbox/batch', { action, ids, confirm: true }, r => r.results.map(x => `#${x.id} ${results[x.state]}`).join('；'));
        bulk.append(text(`已选 ${ids.length} 段`), button('批量补发', () => batch('resend'), '', reason),
          button('批量删除', () => batch('delete'), 'danger'));
      }
      for (const item of visible) {
        const scope = `${target(item)} · #${item.id} 第 ${item.segment + 1} 段 · 附件 ${item.attachment_count} 个`;
        const row = group('article', '', text(scope), text(`${date(item.created)} · ${date(item.expires)} 到期`));
        if (item.state === 'manual') {
          const check = input('', 'checkbox');
          check.onchange = () => {
            if (check.checked && selected.size >= 50) { check.checked = false; return; }
            if (check.checked) selected.add(item.id); else selected.delete(item.id);
            update();
          };
          row.append(group('label', 'line row', check, text('超限待补发（最多选 50 段）')));
        } else row.append(note('结果未知 · 请先核对聊天记录'));
        row.append(node('p', item.body, 'body'), line(button('确认补发', () => confirm('确认补发',
          `${risk}。仅补发 ${scope}，不重跑 Dot。`, 'inbox/resend', { id: item.id, confirm_duplicate: true }, r => results[r.state]), '', reason),
          button('删除', () => confirm('删除记录', `${scope} 的正文与附件将清除，不可恢复。`, 'inbox/delete', { id: item.id }), 'danger')));
        list.append(row);
      }
    }
    channel.onchange = state.onchange = filter;
    filter();
    const open = section('未决交互');
    const active = interactions.items.filter(i => i.expires > now());
    if (!active.length) open.append(text('暂无有效请求。已处理或到期的请求不再显示。'));
    for (const i of active) {
      const submitting = i.state === 'submitting';
      open.append(group('article', '', text(`${i.platform_id} · #${i.code} · ${i.kind}`),
        text(`${submitting ? '提交中' : i.state === 'open' ? '待处理' : '待核实'} · ${date(i.expires)} 到期`),
        button('只读刷新', () => run(async () => {
          const result = await post('interactions/refresh', { code: i.code });
          return result.respondable ? '请求仍可回应' : '请在 ChatGPT 核对处理状态';
        }), '', submitting ? '正在提交' : reason)));
    }
    if (inbox.reviews.length) open.append(note(`来源核实记录 ${inbox.reviews.length} 条，请在 ChatGPT 核对。`));
    const advice = { access_challenge: '访问质询已暂停请求，请手动核实账号。', reauth_required: '请重新授权。',
      account_drift: '请核对账号和工作区后重新绑定。', workspace_suspended: '请核实工作区可用状态。',
      outcome_unknown: '请先核对上游记录，避免重复操作。', save_failed: '请核对配置写入权限和实际开关。',
      instance_busy: '请等待旧实例退出。', request_expired: '请获取新的请求。', protocol_error: '请检查协议兼容性。' };
    const diag = section('脱敏诊断', text(`最近记录 · ${events.length} 条`));
    if (events.length) diag.append(note(`${date(events[0].time)} · ${events[0].code} · ${advice[events[0].code] || '请检查网络、代理和平台状态。'}`));
    else diag.append(text('暂无错误记录。'));
    diag.append(button('导出诊断', () => {
      const data = events.map(({ time, code }) => ({ time, code }));
      const url = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: 'application/json' }));
      const a = node('a'); a.download = 'dot-diagnostics.json'; a.href = url; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }));
    panel.append(open, diag);
  }
  function render() {
    const s = status;
    const auth = { ready: '已登录', missing: '未登录', reauth_required: '需重新授权' };
    const state = s.blocked ? '访问质询，已停止请求' : s.paused ? '已暂停' : s.listening ? '监听中' : '未监听';
    const themePicker = select(themes, theme);
    themePicker.className = 'theme-select';
    attr(themePicker, 'aria-label', '界面主题');
    themePicker.onchange = () => run(async () => {
      await post('theme', { theme: themePicker.value });
      return '已保存主题';
    });
    const header = group('header', '',
      node('span', 'ASTRBOT EXTENSION', 'eyebrow'),
      group('div', 'line header-top', node('h1', 'Openai Dot'), group('label', 'line label', node('span', '主题'), themePicker)),
      line(node('span', `${auth[s.credential] || '账号待核实'} · ${state}`, 'pill label'),
        text('最近同步 · ' + date(s.last_sync)), button('刷新状态', refresh)));
    const nav = group('div', 'line tabs');
    attr(nav, 'role', 'tablist'); attr(nav, 'aria-label', 'Openai Dot 管理');
    const message = node('p', notice, failure ? 'error' : '');
    message.id = 'notice'; message.tabIndex = -1; attr(message, 'role', failure ? 'alert' : 'status');
    const panels = [];
    async function switchTab(next) {
      if (busy || next === tab) return;
      if (dialog.open) {
        cancel();
        if (dialog.open) return;
      }
      tab = next;
      await refresh();
      document.getElementById('tab-' + tab)?.focus();
    }
    tabs.forEach((name, i) => {
      const b = button(name, () => switchTab(i));
      b.id = 'tab-' + i; b.tabIndex = i === tab ? 0 : -1;
      attr(b, 'role', 'tab'); attr(b, 'aria-selected', i === tab); attr(b, 'aria-controls', 'panel-' + i);
      b.onkeydown = event => {
        const keys = { ArrowLeft: (i + 2) % 3, ArrowRight: (i + 1) % 3, Home: 0, End: 2 };
        if (!Object.hasOwn(keys, event.key)) return;
        event.preventDefault(); return switchTab(keys[event.key]);
      };
      nav.append(b);
      const panel = node('div'); panel.id = 'panel-' + i; panel.hidden = i !== tab;
      attr(panel, 'role', 'tabpanel'); attr(panel, 'aria-labelledby', b.id);
      panels.push(panel);
    });
    [account, channelPage, inboxPage][tab](panels[tab]);
    page.replaceChildren(header, nav, message, ...panels);
    clearTimeout(timer);
    clearTimeout(pollTimer);
    const deadlines = [channels?.challenge, ...(interactions?.items || []), ...(inbox?.items || [])]
      .filter(row => row && row.expires > now()).map(row => row.expires * 1000 + offset);
    if (device) deadlines.push(device.until);
    if (deadlines.length) timer = setTimeout(() => {
      clearTimeout(pollTimer);
      if (device && Date.now() >= device.until) {
        device = null; status.device = 'expired'; notice = '设备码已过期，已自动停止检查，请重新申请。';
      }
      if (pairing && pairing.expires <= now()) pairing = null;
      if (!busy) render();
      else page.querySelectorAll('output').forEach(el => el.remove());
    }, Math.max(0, deadlines.reduce((a, b) => Math.min(a, b), Date.now() + 2147483646) - Date.now() + 1));
    if (s.device === 'pending' && device && device.nextPoll < device.until && !forbidden) {
      pollTimer = setTimeout(pollDevice, Math.max(0, device.nextPoll - Date.now()));
    }
  }
  function pollDevice() {
    if (forbidden || !device || Date.now() >= device.until || status?.device !== 'pending') return;
    if (busy || dialog.open) {
      pollTimer = setTimeout(pollDevice, 1000);
      return;
    }
    checkDevice();
  }
  async function checkDevice() {
    let result;
    await run(async () => {
      if (device) device.nextPoll = Date.now() + 30000;
      result = await post('device/poll');
      if (result.state === 'pending') return device ? '仍在等待授权（每 30 秒自动检查）' : '仍在等待授权';
      if (result.room_error) {
        failure = true;
        return `账号已授权，读取 Dot 失败（${result.room_error}）。请点击「选择 Dot」重试。`;
      }
      if (result.rooms) return roomNotice(result);
      return result.room_id ? '已绑定唯一可用的 Dot。' : '请核对账号状态';
    });
    if (!status?.room_id) showRooms(result);
  }
  return refresh();
}
