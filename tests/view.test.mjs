import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mount } from '../views/dot/app.js';

const file = name => readFileSync(new URL('../views/dot/' + name, import.meta.url), 'utf8');
const xss = '<img src=x onerror=alert(1)>';
const event = { preventDefault() {} };
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.text = ''; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this.text = ''; }
  setAttribute(k, v) { this.attrs[k] = v; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(''); }
  all() { return [this, ...this.children.flatMap(c => c.all())]; }
  focus() { document.activeElement = this; }
  showModal() { this.open = true; this.previous = document.activeElement; }
  close() { this.open = false; this.previous?.focus(); }
  click() { assert.ok(!this.disabled); this.focus(); return this.onclick(); }
}
async function start(options = {}) {
  const page = new Element('main'), modal = new Element('dialog');
  page.id = 'page'; modal.id = 'review';
  const all = () => [...page.all(), ...modal.all()];
  globalThis.document = { documentElement: new Element('html'), createElement: tag => new Element(tag), getElementById: id => all().find(el => el.id === id) };
  globalThis.window = { addEventListener(k, fn) { this[k] = fn; }, confirm: () => false };
  const clock = Math.floor(Date.now() / 1000);
  const status = { account: '***123', now: clock, device: 'idle', room_name: xss, room_id: 'r',
    listening: true, credential: 'ready', relay_enabled: true, pending: 2, channel_count: 1,
    sync_mode: 'assistant_only', defaults: { label_self: true, catchup_count: 20, catchup_hours: 24, retention_days: 7 }, ...options.status };
  const item = { platform_id: 'wx', sender: '***456', created: clock, expires: clock + 300, segment: 0, attachment_count: 0, body: xss };
  const data = { status, channels: { channels: [], challenge: null }, interactions: { items: [] }, diagnostics: { events: [] },
    inbox: { items: [{ ...item, id: 1, state: 'manual' }, { ...item, id: 2, state: 'uncertain' }], reviews: [] } };
  const writes = [];
  const bridge = { ready() {}, apiGet(path) {
    if (this.deny === path) throw Object.assign(new Error('private'), { status: 403 });
    return structuredClone(data[path]);
  }, apiPost(path, body) { writes.push([path, body]); return this.reply(path, body); }, ...options.bridge };
  const btn = (name, root = modal.open ? modal : page) => {
    const b = root.all().find(el => el.tag === 'button' && el.textContent === name);
    assert.ok(b, name); return b;
  };
  const submit = () => modal.all().find(el => el.tag === 'form').onsubmit(event);
  await mount(bridge);
  return { page, modal, btn, bridge, writes, data, submit, status, all, item };
}

test('scoped dark theme tokens, host variable fallback, no remote or unsafe rendering', () => {
  const css = file('style.css'), html = file('index.html'), app = file('app.js');
  for (const token of ['--fallback-bg: #0B1120', '--fallback-surface: #121B30', '--fallback-accent: #8AB4F8',
    '--astrbot-color-background', 'data-theme="light"', 'data-theme-mode="host"',
    'prefers-reduced-motion: reduce', 'overflow-wrap: anywhere']) assert.ok(css.includes(token), token);
  assert.ok(html.includes('data-theme="dark"') && html.includes('Openai Dot'));
  assert.doesNotMatch(css, /@import|@font-face|url\(|gradient|translate|scale\(|transform|animation|transition:\s*all/i);
  assert.equal(css.match(/shadow:/g).length, 1);
  assert.match(css, /#dot dialog\s*\{[^}]*box-shadow:/);
  assert.doesNotMatch(html, /<img|https?:|<iframe/i);
  assert.doesNotMatch(html + app, /innerHTML|outerHTML|insertAdjacentHTML|document.write|window.open|eval\(/);
});

test('theme survives remount without storage and ignores host updates in manual mode', async () => {
  let update;
  const bridge = { getContext: () => ({ isDark: false }), onContext(fn) { update = fn; } };
  const picker = page => page.all().find(el => el.attrs['aria-label'] === '界面主题');
  let ui = await start({ bridge });
  assert.equal(picker(ui.page).value, 'host');
  assert.equal(document.documentElement.attrs['data-theme'], 'light');
  for (const mode of ['light', 'dark', 'host']) {
    ui.bridge.reply = (path, body) => { assert.equal(path, 'theme'); ui.status.theme = body.theme; };
    const field = picker(ui.page);
    field.value = mode; await field.onchange();
    ui = await start({ bridge, status: { theme: ui.status.theme } });
    assert.equal(picker(ui.page).value, mode);
    update({ isDark: mode !== 'dark' });
    assert.equal(document.documentElement.attrs['data-theme'], mode === 'host' ? 'dark' : mode);
  }
});

test('first and subsequent 403 erase all business DOM including open dialogs', async () => {
  const first = await start({ bridge: { deny: 'status' } });
  assert.equal(first.page.textContent, '无权访问此页面。返回');
  const { page, btn, modal, bridge, submit } = await start();
  btn('配置代理').click();
  bridge.reply = () => { throw { response: { status: 403 } }; };
  await submit();
  assert.equal(page.textContent, '无权访问此页面。返回');
  assert.equal(modal.textContent, ''); assert.equal(modal.open, false);
});

test('real tab renderer, keyboard, untrusted text, settings and prefix gating', async () => {
  const { page, data, btn, all, status, modal } = await start();
  assert.ok(page.textContent.includes(xss));
  data.channels.channels.push({ ...status.defaults, platform_id: xss, sender: '***', adapter: 'aiocqhttp',
    mode: 'direct', state: 'active', sync_mode: 'inherit', prefixes: ['*dot'], hint: '请在 AstrBot 平台页重新扫码' });
  await btn('连接与账号').onkeydown({ ...event, key: 'ArrowRight' });
  assert.equal(document.activeElement.attrs['aria-selected'], 'true');
  assert.match(page.textContent, /继承：仅 Dot/); assert.match(page.textContent, /重新扫码/);
  btn('编辑').click();
  const mode = modal.all().find(n => n.tag === 'select'), prefix = modal.all().find(n => n.value === '*dot');
  assert.equal(prefix.disabled, true);
  mode.value = 'prefix'; mode.onchange(); assert.equal(prefix.disabled, false);
  modal.oncancel(event);
  assert.equal(document.activeElement.textContent, '编辑');
  await btn('渠道与同步').onkeydown({ ...event, key: 'End' });
  assert.ok(page.textContent.includes(xss)); assert.ok(!all().some(n => n.tag === 'img'));
  await btn('收件箱与诊断').onkeydown({ ...event, key: 'Home' });
  assert.equal(document.activeElement.textContent, '连接与账号');
});

test('proxy failure retains draft, dirty cancellation, explicit retry and 403 on later read', async () => {
  const { page, btn, bridge, writes, modal, status, submit } = await start({ status: { proxy_url: 'http://***@old:90' } });
  btn('配置代理').click();
  const field = modal.all().find(el => el.type === 'text');
  assert.equal(field.value, '');
  field.value = 'socks5h://user:secret@localhost:1080';
  modal.children[0].oninput();
  const leave = { ...event }; window.beforeunload(leave); assert.equal(leave.returnValue, '');
  modal.oncancel(event); assert.ok(modal.open);
  await btn('渠道与同步', page).click(); assert.ok(modal.open);
  bridge.reply = () => { throw new Error('secret'); };
  await submit();
  assert.equal(field.value, writes[0][1].proxy_url);
  assert.ok(modal.textContent.includes('当前生效：http://***@old:90'));
  assert.ok(!modal.textContent.includes('secret')); btn('重试');
  bridge.reply = () => { status.proxy_url = 'socks5h://***@localhost:1080'; };
  await submit(); assert.equal(writes.length, 2); assert.ok(!modal.open);
  assert.ok(page.textContent.includes(status.proxy_url)); assert.ok(!page.textContent.includes('secret'));
  bridge.deny = 'diagnostics'; await btn('收件箱与诊断').click();
  assert.equal(page.textContent, '无权访问此页面。返回');
});

test('enabled relay configuration does not imply active listening', async () => {
  const { page, btn, status } = await start({ status: { listening: false } });
  assert.equal(page.all().find(el => el.attrs.role === 'switch').checked, true);
  assert.match(page.textContent, /转发配置已启用 · 未监听/);
  assert.doesNotMatch(page.textContent, /转发已开启/);
  status.paused = true;
  await btn('刷新状态').click();
  assert.match(page.textContent, /转发配置已启用 · 已暂停/);
  assert.doesNotMatch(page.textContent, /转发已开启/);
});

test('relay saves are not optimistic; conflict reads committed state, retry only on submit', async () => {
  const { page, bridge, status, writes, modal, submit } = await start({ status: { relay_enabled: false } });
  const toggle = page.all().find(el => el.attrs.role === 'switch');
  toggle.checked = true; toggle.onchange(); assert.equal(toggle.checked, false);
  bridge.reply = () => { throw Error('save_conflict'); };
  await submit(); assert.match(modal.textContent, /保存冲突.*当前生效：关闭|当前生效：关闭.*保存冲突/);
  assert.equal(writes.length, 1);
  bridge.reply = () => { status.relay_enabled = true; };
  await submit(); assert.deepEqual(writes[1], ['relay', { relay_enabled: true }]);
  assert.match(page.textContent, /转发已开启/);
});

test('uncertain excluded from bulk, single risk and target, cancel sends nothing', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { btn, page, modal, writes, bridge, submit } = await start();
  await btn('收件箱与诊断').click();
  const checks = page.all().filter(el => el.type === 'checkbox');
  assert.equal(checks.length, 1);
  checks[0].checked = true; checks[0].onchange();
  btn('批量删除').click(); btn('取消').click(); assert.equal(writes.length, 0);
  btn('批量补发').click(); bridge.reply = () => ({ results: [{ id: 1, state: 'sent_called' }] });
  await submit(); assert.deepEqual(writes, [['inbox/batch', { ids: [1], action: 'resend', confirm: true }]]);
  const filter = page.all().filter(el => el.tag === 'select').at(-1);
  filter.value = 'uncertain'; filter.onchange(); assert.ok(!page.all().some(el => el.type === 'checkbox'));
  btn('确认补发').click();
  assert.match(modal.textContent, /这条消息可能已发出。请先核对聊天记录，重复发送可能产生两条消息/);
  assert.match(modal.textContent, /wx · \*\*\*456 · #2 第 1 段/);
  btn('取消').click(); assert.equal(writes.length, 1);
});

test('device code is click-only and expires without network polling', async t => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.now() });
  const { status, btn, bridge, writes, page } = await start({ status: { credential: 'missing', account: null, relay_enabled: false } });
  assert.equal(writes.length, 0);
  bridge.reply = () => { status.device = 'pending'; return { state: 'pending', user_code: 'USERCODE', expires_in: 5 }; };
  await btn('获取设备码').click(); assert.match(page.textContent, /USERCODE/);
  t.mock.timers.tick(5100); assert.doesNotMatch(page.textContent, /USERCODE/);
  assert.match(page.textContent, /过期/); assert.deepEqual(writes, [['device/start', {}]]);
});

test('device polling resumes after a dialog spans the scheduled check', async t => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.now() });
  const { status, btn, bridge, writes, modal } = await start({ status: { credential: 'missing', account: null, relay_enabled: false } });
  bridge.reply = path => {
    status.device = 'pending';
    return path === 'device/start' ? { state: 'pending', user_code: 'CODE99', expires_in: 90 } : { state: 'pending' };
  };
  await btn('获取设备码').click();
  btn('配置代理').click();
  t.mock.timers.tick(32000);
  assert.ok(modal.open);
  assert.deepEqual(writes, [['device/start', {}]]);
  btn('取消').click();
  t.mock.timers.tick(1100);
  for (let i = 0; i < 10; i++) await Promise.resolve();
  assert.deepEqual(writes, [['device/start', {}], ['device/poll', {}]]);
});

test('device copy fallback reminds user and auto-polls every 30s until authorized', async t => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.now() });
  const { status, btn, bridge, writes, page } = await start({ status: { credential: 'missing', account: null, relay_enabled: false } });
  let copied = false;
  globalThis.document.body = { append() {}, remove() {} };
  globalThis.document.execCommand = cmd => { copied = cmd === 'copy'; return true; };
  bridge.reply = path => {
    if (path === 'device/start') { status.device = 'pending'; return { state: 'pending', user_code: 'CODE99', expires_in: 90 }; }
    status.device = 'authorized'; status.credential = 'ready'; status.account = '***123';
    return { state: 'authorized' };
  };
  await btn('获取设备码').click();
  await btn('复制').click();
  assert.ok(copied);
  assert.match(page.textContent, /已复制.*检查授权/);
  t.mock.timers.tick(30100);
  for (let i = 0; i < 10; i++) await Promise.resolve();
  assert.deepEqual(writes, [['device/start', {}], ['device/poll', {}]]);
  t.mock.timers.tick(60000);
  assert.equal(writes.length, 2);
});

test('pairing offers explicit bot selection and manual fallback without submitting hidden values', async () => {
  const { btn, modal, writes, bridge, data, submit } = await start({ status: { relay_enabled: false } });
  data.channels.platforms = [{ platform_id: '123', adapter: 'weixin_oc' },
    { platform_id: 'ws', adapter: 'qq_official' }, { platform_id: 'hook', adapter: 'qq_official_webhook' },
    { platform_id: '测试机器人', adapter: 'aiocqhttp' }, { platform_id: xss, adapter: 'lark' }];
  await btn('渠道与同步').click();
  btn('绑定渠道').click();
  const picker = modal.all().find(e => e.tag === 'select'), field = modal.all().find(e => e.tag === 'input');
  assert.deepEqual(picker.children.map(o => o.textContent),
    ['请选择机器人', '微信 · 123', 'QQ 官方机器人（WebSocket） · ws', 'QQ 官方机器人（Webhook） · hook',
      'QQ（OneBot v11） · 测试机器人', '飞书 · ' + xss, '手动输入机器人 ID']);
  assert.equal(picker.value, '');
  assert.ok(picker.required && field.disabled && !modal.all().some(e => e.tag === 'img'));
  picker.value = ':manual'; picker.onchange();
  assert.equal(field.disabled, false);
  field.value = ' wx2 ';
  bridge.reply = () => { throw new Error('409'); };
  await submit();
  assert.deepEqual(writes[0], ['pair/start', { platform_id: 'wx2' }]);
  picker.value = '测试机器人'; picker.onchange();
  assert.ok(field.disabled);
  bridge.reply = () => ({});
  await submit();
  assert.deepEqual(writes[1], ['pair/start', { platform_id: '测试机器人' }]);
});

test('pairing clears command at review and binds only after human confirmation', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { btn, modal, bridge, writes, data, submit, item, page } = await start({ status: { relay_enabled: false } });
  await btn('渠道与同步').click();
  btn('绑定渠道').click();
  assert.match(modal.textContent, /未找到可配对.*\/sid.*机器人 ID.*UID.*UMO/);
  modal.all().find(e => e.tag === 'input').value = 'wx';
  bridge.reply = path => {
    if (path === 'pair/start') {
      data.channels.challenge = { id: 5, platform_id: 'wx', state: 'open', expires: item.expires };
      return { id: 5, command: '/dot pair TEMP', expires: item.expires };
    }
    data.channels.challenge = null;
    data.channels.challenge = null;
    data.status.relay_enabled = true;
    return { relay_enabled: true };
  };
  await submit(); assert.match(page.textContent, /TEMP/);
  assert.match(page.textContent, /可用插件.*astrbot_plugin_dot/);
  Object.assign(data.channels.challenge, { state: 'review', sender: '***123', review: 'opaque' });
  await btn('刷新配对').click();
  assert.doesNotMatch(page.textContent, /TEMP|opaque|可用插件/);
  btn('确认绑定并开启转发').click(); assert.match(modal.textContent, /wx · \*\*\*123.*所有有效渠道/);
  assert.deepEqual(writes, [['pair/start', { platform_id: 'wx' }]]);
  await submit(); assert.deepEqual(writes[1], ['pair/confirm', { id: 5, review: 'opaque', enable_relay: true }]);
  assert.match(page.textContent, /转发开关已开启/);
});

test('active relay allows pairing in one request and reports partial success without retrying pairing', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { btn, modal, bridge, writes, data, submit, item, page } = await start();
  data.channels.challenge = { id: 7, platform_id: 'wx', state: 'review', sender: '***456',
    review: 'opaque', expires: item.expires };
  await btn('渠道与同步').click();
  assert.doesNotMatch(page.textContent, /请先关闭转发/);
  btn('确认绑定并开启转发').click();
  assert.match(modal.textContent, /短暂停止监听/);
  btn('取消').click();
  assert.equal(writes.length, 0);
  btn('确认绑定并开启转发').click();
  bridge.reply = () => {
    data.channels.challenge = null;
    data.status.relay_enabled = false;
    return { relay_enabled: false, relay_error: 'save_failed' };
  };
  await submit();
  assert.deepEqual(writes, [['pair/confirm', { id: 7, review: 'opaque', enable_relay: true }]]);
  assert.ok(!modal.open);
  assert.match(page.textContent, /绑定已完成.*无需重新配对/);
  assert.doesNotMatch(page.textContent, /转发开关已开启/);
});

test('first selection explains empty results, retries and confirms a verified primary', async () => {
  const { btn, page, modal, bridge, writes, submit } = await start({ status: { room_id: null, room_name: null } });
  bridge.reply = () => ({ rooms: [], discovery: { total: 2, missing_room: 1, invalid: 1 } });
  await btn('选择 Dot').click();
  assert.match(page.textContent, /缺少房间 ID.*成员信息无效/);
  assert.ok(!modal.open);
  bridge.reply = () => ({ rooms: [{ id: 'r', name: 'Primary' }], discovery: { total: 0, primary: true } });
  await btn('选择 Dot').click();
  assert.match(modal.textContent, /主 Dot/);
  bridge.reply = () => ({ frozen_count: 0 });
  await submit();
  assert.deepEqual(writes.at(-1), ['select', { room_id: 'r' }]);
});

test('login with several Dots opens the picker without binding the first', async () => {
  const { status, btn, bridge, modal, writes, submit } = await start({
    status: { credential: 'missing', account: null, device: 'pending', room_id: null, room_name: null } });
  bridge.reply = () => {
    Object.assign(status, { account: '***123', credential: 'ready', device: 'authorized' });
    return { state: 'authorized', rooms: [{ id: 'a', name: 'A' }, { id: 'b', name: 'B' }] };
  };
  await btn('检查授权').click();
  assert.deepEqual(writes, [['device/poll', {}]]);
  assert.ok(modal.open);
  modal.all().find(n => n.tag === 'select').value = 'b';
  bridge.reply = () => ({ frozen_count: 0 });
  await submit();
  assert.deepEqual(writes.at(-1), ['select', { room_id: 'b' }]);
});

test('room switch previews frozen count and binds confirmation to prior room', async () => {
  const { btn, modal, bridge, writes, submit } = await start();
  bridge.reply = path => path === 'rooms' ? { rooms: [{ id: 'dest', name: xss }] } : { frozen_count: 2 };
  await btn('切换 Dot').click(); assert.match(modal.textContent, /当前 2 段/);
  btn('取消').click(); assert.deepEqual(writes, [['rooms', {}]]);
  await btn('切换 Dot').click(); await submit();
  assert.deepEqual(writes[2], ['switch', { room_id: 'dest', previous_room: 'r', confirm: true }]);
});
