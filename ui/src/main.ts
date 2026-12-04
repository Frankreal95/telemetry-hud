import { App, applyDocumentTheme, applyHostStyleVariables } from '@modelcontextprotocol/ext-apps';
import { lang, setLanguage, t, type Key } from './i18n';

const providers = { antigravity: 'Antigravity', codex: 'Codex', claude: 'Claude Code' };
type Engine = keyof typeof providers;
type Oven = 'cooking' | 'simmering' | 'idle';
type Tab = 'usage' | 'cache' | 'pricing';
type Price = 'input' | 'cache_read' | 'cache_write_5m' | 'cache_write_1h' | 'output';
type Pricing = Record<string, Partial<Record<Price, number>>>;
type Stats = {
  total: number; cost: number; events: number; net_savings_usd: number;
  input_cache_read_rate: number | null; priced_coverage_pct: number | null;
  comparable_sample_coverage_pct: number | null; comparable_samples: number
};
type Diagnostic = Omit<Stats, 'cost' | 'total'>;
type Model = Stats & { engine: Engine; model: string; priced: boolean };
type Drop = {
  session_key: string; event_key: string; ts_ms: number; model: string;
  input_cache_read_rate: number; prev_rate: number | null; reason: Key; sample_kind: Key
};
type Activity = { server_now_ms: number; engines: Record<Engine, { state: Oven; active_sessions: number }> };
type Quota = { window_minutes: number; used_percent: number; resets_at: number };
type Cockpit = {
  seq: number; window: string; bucket_minute: number; timezone: string; activity: Activity;
  coverage: { archive_reader_missing: boolean; backfilling: boolean; active_files_scanned: number; parse_errors: number; zst_total: number; zst_done: number };
  summary: { total_tokens: number; api_equiv_cost: number; by_engine: Record<Engine, Stats>; by_model: Model[] };
  hours_24: (Record<Engine, number> & { total: number; label: string })[];
  heatmap_7x24: { date: string; hours: number[] }[];
  top_peaks: { slot: string; total_tokens: number; input_cache_read_rate: number | null; top_model: string }[];
  codex_rate_limit: Quota & { sampled_at: string; secondary?: Quota };
  claude_rate_limit: {
    five_hour_percent: number; seven_day_percent: number; five_hour_resets_at: number;
    seven_day_resets_at: number; sampled_at: string
  };
  cache_diagnostics: {
    global: Diagnostic; by_engine: Record<Engine, Diagnostic>; drops: Record<Engine, Drop[]>;
    ag_buckets: { key: Key; input_tokens: number; calls: number }[]
  }
};
type Step = {
  planner_turn: number; step_index: number; model: string; total_input: number; input_cache_read_rate: number | null;
  cache_drop_reason: Key | ''; tools: string[]; skills: string[]
};
type Detail = { conversation_id: string; title: string; steps: Step[]; input_cache_read_rate: number | null; error?: string };
type Overview = {
  days: number; conversations: { conversation_id: string; title: string }[];
  kpis: { execution_success_rate: number; background_task_count: number; error_count: number };
  tool_stats: { name: string; calls: number; errors: number; nonzero_exits: number }[];
  skill_subagent_stats: { subagent_calls: number; skills: { name: string; activations: number }[] }
};
type Dashboard = { cockpit: Cockpit; overview: Overview; selected_detail: Detail | null; pricing: Pricing };
const engines = Object.keys(providers) as Engine[];
const priceFields: Price[] = ['input', 'cache_read', 'cache_write_5m', 'cache_write_1h', 'output'];
const app = new App({ name: 'Telemetry HUD', version: '3.0.0' }, {});
const root = document.querySelector<HTMLElement>('#app')!;
const status = document.querySelector<HTMLElement>('#status')!;
document.documentElement.lang = lang;
status.textContent = t('connecting');
let dash: Dashboard, tab: Tab = 'usage', engine: Engine = 'antigravity', filter: Engine | '' = '';
let win = '24h', days = 14, selected = '', theme: 'mint' | 'dark' = 'mint';
let group = true, sort: 'total' | 'cost' | 'input_cache_read_rate' = 'total';
let busy = false, sendEnabled = false, lastSuccess = 0, notice: Key | '' = '';
let rangeRequest = 0, detailRequest = 0, historyRequest = 0, saving = false;
const closed = new Set<Engine>();
const drafts = new Map<string, string>();
const esc = (s: unknown) => String(s ?? '').replace(/[&<>"']/g, char =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]!));
function formats(locale: string) {
  return {
    compact: new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }),
    money: new Intl.NumberFormat(locale, { style: 'currency', currency: 'USD' })
  };
}
const locales = { en: formats('en'), 'zh-CN': formats('zh-CN') };
const compact = (n: number) => locales[lang].compact.format(n);
const money = (n: number) => locales[lang].money.format(n);
const pct = (n: number | null) => n == null ? '—' : `${n.toFixed(1)}%`;
const hit = (n: number | null) => n == null ? '—' : `${(100 * n).toFixed(2)}%`;
const period = (v: string) => t(v.endsWith('h') ? 'hours' : 'days', parseInt(v));
const button = (action: string, value: string, label: string, active = false, title = '') =>
  `<button data-action="${action}" data-value="${esc(value)}" data-key="${esc(action + ':' + value)}"
    aria-pressed="${active}"${title ? ` title="${esc(title)}"` : ''}>${esc(label)}</button>`;
const panel = (title: string, body: string, controls = '') =>
  `<section class="panel"><header><h2>${esc(title)}</h2>${controls}</header>${body}</section>`;
const kpi = (label: Key, value: string, hint = '') =>
  `<div class="kpi"><span>${t(label)}</span><strong>${esc(value)}</strong><small>${esc(hint)}</small></div>`;
const cell = (text: unknown) => `<td>${esc(text)}</td>`;
const row = (key: string, cells: string[]) => `<tr data-key="${esc(key)}">${cells.join('')}</tr>`;
function table(labels: Key[], rows: string[], cls = '') {
  const header = labels.map(k => `<th scope="col">${t(k)}</th>`).join('');
  const empty = `<tr><td colspan="${labels.length}">${t('empty')}</td></tr>`;
  return `<div class="scroll"><table class="${cls}"><thead><tr>${header}</tr></thead>
    <tbody>${rows.join('') || empty}</tbody></table></div>`;
}

// Reconcile siblings by stable keys. Scene children and live input values belong to their controllers.
function reconcile(parent: Element, template: Element | DocumentFragment) {
  const key = (n: Node) => n instanceof Element ? n.getAttribute('data-key') : null;
  const keyed = new Map(Array.from(parent.children).map(n => [key(n), n]));
  let cursor = parent.firstChild;
  for (const fresh of Array.from(template.childNodes)) {
    const id = key(fresh);
    let node: ChildNode | null = id ? keyed.get(id) ?? null : cursor;
    if (node && (node.nodeName !== fresh.nodeName || key(node) !== id)) node = null;
    if (!node) {
      node = fresh.cloneNode(true) as ChildNode;
      parent.insertBefore(node, cursor);
    } else {
      if (node !== cursor) parent.insertBefore(node, cursor);
      if (node instanceof Element && fresh instanceof Element) {
        for (const a of Array.from(node.attributes)) if (!fresh.hasAttribute(a.name)) node.removeAttribute(a.name);
        for (const a of Array.from(fresh.attributes)) {
          if (node.getAttribute(a.name) !== a.value) node.setAttribute(a.name, a.value);
        }
        if (!node.hasAttribute('data-scene')) reconcile(node, fresh);
      } else if (node.nodeValue !== fresh.nodeValue) node.nodeValue = fresh.nodeValue;
    }
    cursor = node.nextSibling;
  }
  while (cursor) {
    const next = cursor.nextSibling;
    cursor.remove();
    cursor = next;
  }
}
const markup = new Map<string, string>();
function patch(id: string, html: string) {
  if (markup.get(id) === html) return;
  const template = document.createElement('template');
  template.innerHTML = html;
  reconcile(document.getElementById(id)!, template.content);
  markup.set(id, html);
}
function reset(at: number) {
  if (!at) return '';
  const seconds = at - Date.now() / 1000;
  if (seconds <= 0) return t('resetting');
  const minutes = Math.ceil(seconds / 60);
  const duration = minutes >= 1440 ? `${t('days', Math.floor(minutes / 1440))} ${t('hours', Math.floor(minutes / 60) % 24)}` :
    minutes >= 60 ? `${t('hours', Math.floor(minutes / 60))} ${t('minutes', minutes % 60)}` : t('minutes', minutes);
  return t('reset', duration);
}
function quota(id: Engine, c: Cockpit) {
  if (id === 'antigravity') {
    const share = c.summary.total_tokens ? c.summary.by_engine[id].total / c.summary.total_tokens : null;
    return t('share', hit(share));
  }
  const cx = c.codex_rate_limit, cc = c.claude_rate_limit;
  if ((id === 'codex' ? cx : cc).sampled_at === 'N/A') return t('noQuota');
  function quotaLine(q: Quota) {
    const duration = q.window_minutes;
    const period = duration % 1440 === 0 ? t('days', duration / 1440) :
      duration % 60 === 0 ? t('hours', duration / 60) : t('minutes', duration);
    return [t('quota', period, pct(q.used_percent)), reset(q.resets_at)].filter(Boolean).join(' · ');
  }
  if (id === 'codex') return [cx, ...(cx.secondary ? [cx.secondary] : [])].map(quotaLine).join('<br>');
  return [[t('fiveHour'), cc.five_hour_percent, cc.five_hour_resets_at],
  [t('sevenDay'), cc.seven_day_percent, cc.seven_day_resets_at]].map(([p, n, at]) =>
    [t('quota', p, pct(Number(n))), reset(Number(at))].filter(Boolean).join(' · ')).join('<br>');
}
function card(id: Engine, c: Cockpit) {
  const e = c.summary.by_engine[id], rate = e.input_cache_read_rate, activity = c.activity.engines[id];
  return `<button class="provider ${id}" data-key="${id}" data-action="filter" data-value="${id}"
    aria-pressed="${filter === id}" title="${t('filter', providers[id])}">
    <span class="provider-heading"><b>${providers[id]}</b><small title="${t('activity', activity.active_sessions)}">${t(activity.state)}</small></span>
    <span class="hero"><strong>${compact(e.total)}</strong><svg viewBox="0 0 88 88" role="img">
      <title>${t('hit')} · ${hit(rate)}</title><circle cx="44" cy="44" r="35" class="track"/>
      <circle cx="44" cy="44" r="35" class="arc" pathLength="100" stroke-dasharray="${100 * (rate ?? 0)} 100"/>
      <text x="44" y="45" text-anchor="middle" dominant-baseline="middle">${hit(rate)}</text></svg></span>
    <span class="sub"><span>${t('hit')}</span>${quota(id, c)}</span>
    <span class="stage" data-scene="${id}" aria-hidden="true"></span></button>`;
}

const cast = { cooking: ['peace', 'chef', 'hot-feet', 'tumble'], simmering: ['notebook', 'stir'], idle: ['tea', 'nap'] } as const;
type Pose = typeof cast[Oven][number];
function luluDefs(id: string): string {
  return `<defs>
    <radialGradient id="${id}-gold" cx=".38" cy=".22" r=".83">
      <stop stop-color="#fff098"/><stop offset=".48" stop-color="#ffd35f"/><stop offset="1" stop-color="#e99d36"/>
    </radialGradient>
    <radialGradient id="${id}-muzzle" cx=".43" cy=".26" r=".83">
      <stop stop-color="#ffbb55"/><stop offset=".64" stop-color="#ff9f3e"/><stop offset="1" stop-color="#e58736"/>
    </radialGradient>
    <linearGradient id="${id}-shorts" x2=".25" y2="1">
      <stop stop-color="#ec9760"/><stop offset=".45" stop-color="#d87c50"/><stop offset="1" stop-color="#ae563d"/>
    </linearGradient>
    <radialGradient id="${id}-fruit" cx=".35" cy=".2" r=".85">
      <stop stop-color="#ffd35f"/><stop offset=".56" stop-color="#ff9e37"/><stop offset="1" stop-color="#e8752e"/>
    </radialGradient>
    <g id="${id}-orange">
      <path d="M50 12q-2-6 3-9" fill="none" stroke="#566b3e" stroke-width="2.6" stroke-linecap="round"/>
      <path fill="url(#${id}-fruit)" d="M38 16c0-6 6-10 12-9 7-2 13 3 13 9 0 6-5 9-12 9-8 0-14-3-13-9Z"/>
      <path d="M42 13q2-3 5-3" fill="none" stroke="#ffe49b" stroke-width="1.8" stroke-linecap="round"/>
    </g>
    <g id="${id}-body">
      <g fill="url(#${id}-gold)"><rect x="33" y="82" width="12" height="14" rx="5"/><rect x="57" y="82" width="12" height="14" rx="5"/>
        <path d="M27 76q0-23 22-24 24-1 27 24l-4 10H31Z"/></g>
      <path fill="url(#${id}-shorts)" d="M27 75q24 6 49-1l-2 14q-4 5-19 4l-1-5-6 1-1 4q-14 2-18-3Z"/>
      <path fill="none" stroke="#f6ad72" stroke-width="2" d="M29 76q24 5 44-1"/>
    </g>
    <g id="${id}-head">
      <g fill="url(#${id}-gold)">
        <path d="M26 36q-9-8-7-16 1-5 14 7ZM69 28q11-12 14-9 2 11-7 17Z"/>
        <path d="M15 51c1-18 14-31 35-31 20-1 32 8 37 28 4 17-10 26-35 27-24 1-39-8-37-24Z"/>
      </g>
      <path fill="url(#${id}-muzzle)" d="M15 55c1-12 18-19 37-18 20-1 35 7 35 19 0 14-15 21-36 21-21 0-38-8-36-22Z"/>
    </g>
    <g id="${id}-eye"><ellipse rx="5.1" ry="6.3" fill="#fffae9"/>
      <ellipse cy="1.1" rx="3.9" ry="4.9" fill="#272334"/><circle cx="-1.2" cy="-.9" r="1.35" fill="white"/></g>
    <path id="${id}-mitt" fill="url(#${id}-gold)" d="M19 60c-4-3-5-7-2-8 2-1 4 3 5 4-1-6-1-12 2-12 3 0 2 8 3 10 2-4 3-10 6-9 3 2 0 9-1 12 5-2 6 2 3 6-4 5-11 5-16-3Z"/>
  </defs>`;
}

function drawLulu(id: string, pose: Pose): string {
  const use = (part: string, transform = '') => `<use href="#${id}-${part}" transform="${transform}"/>`;
  const gold = `url(#${id}-gold)`;
  const sleepy = pose === 'nap';
  const smiling = pose === 'peace' || pose === 'tumble' || pose === 'tea';
  const eyes = sleepy || smiling
    ? `<path d="${sleepy ? 'M33 36q4 5 9 0m16-1q5 5 10-1' : 'M32 37q4-8 10-2m16 0q5-7 10 1'}" fill="none" stroke="#49312b" stroke-width="3.1" stroke-linecap="round"/>`
    : use('eye', 'translate(36 36)') + use('eye', 'translate(65 36)');
  let mouth = '<path d="M46 61q6 5 12-1" fill="none" stroke="#7f452f" stroke-width="2.2" stroke-linecap="round"/>';
  if (smiling) mouth = '<path fill="#422b2c" d="M40 56q10 4 22-1-1 13-12 12-8 0-10-11Z"/><path fill="#fff1d7" d="M45 57q7 2 13-1-1 5-7 5-5 0-6-4Z"/>';
  if (pose === 'hot-feet') mouth = '<ellipse cx="52" cy="60" rx="5" ry="7" fill="#563332"/>';
  if (pose === 'chef') mouth = '<path fill="#523327" d="m43 60 16-1-1 5-4-2-8 2Z"/><path fill="ivory" d="m44 60 4 1-2 3Z"/>';
  const fruit = use('orange', pose === 'peace' ? 'translate(2 -12)' : 'translate(0 -3)');
  const face = use('head') + eyes + mouth + (pose === 'peace' ? `<g data-gesture>${fruit}</g>` : fruit);
  const body = use('body');
  const paw = (x: number, y: number, angle: number) =>
    `<ellipse transform="translate(${x} ${y}) rotate(${angle})" rx="6.3" ry="10.3" fill="${gold}"/>`;
  const limbs = paw(32, 73, -35) + paw(69, 73, 35);
  const spoon = '<path d="m21 68-9-25" stroke="#5e4a3d" stroke-width="4" stroke-linecap="round"/><ellipse cx="10" cy="37" rx="6.8" ry="12" transform="rotate(-26 10 37)" fill="#554a44"/><path d="M6 32q1 8 6 11" fill="none" stroke="#a2927e" stroke-width="2"/>';

  switch (pose) {
    case 'peace':
      return body + face + use('mitt', 'translate(-12 1)') + use('mitt', 'translate(112 1) scale(-1 1)');
    case 'chef':
      return body + face + paw(72, 72, 22) + `<g data-gesture>${spoon}${paw(23, 65, -45)}</g>`;
    case 'hot-feet':
      return `<g transform="rotate(9 53 74)">${body}</g>${face}${paw(22, 63, -54)}${paw(82, 58, 45)}
        <path d="m84 31 4-6m1 13 6-2" stroke="#db7437" stroke-width="2.8" stroke-linecap="round"/>`;
    case 'tumble':
      return `<g transform="rotate(48 51 52)">${body}${face}${limbs}</g>`;
    case 'notebook':
      return `<g transform="translate(2 4)"><g transform="translate(-7 5) rotate(76 52 65)">${body}</g>
        <g transform="translate(13 1) scale(.85)">${face}</g>
        <path d="M15 80q19-6 39 0 14-7 34-5l7 13q-22-1-39 4-22-4-45-1Z" fill="#a46a49"/>
        <path d="M16 77q21-4 38 2 15-8 34-6l5 12q-21 0-38 5-21-5-42-2Z" fill="#fff5d8" stroke="#bd9568" stroke-width="1.6"/>
        <path d="m54 80 1 9m8-9 15-3m-13 6 15-3" stroke="#cbb490" fill="none"/>
        ${paw(74, 70, 48)}<g data-gesture><path d="m36 63 17 20" stroke="#526c75" stroke-width="3.8"/>${paw(38, 72, -64)}</g></g>`;
    case 'stir':
      return body + face + `<path d="M20 78h57q-1 16-26 16T20 78" fill="#597f79"/><ellipse cx="49" cy="78" rx="28" ry="5.6" fill="#a6b5a2"/>
        <ellipse cx="49" cy="78" rx="23" ry="3.5" fill="#aa5938"/><g data-gesture><path d="m37 61 17 18" stroke="#724e37" stroke-width="4.5" stroke-linecap="round"/>${paw(34, 68, -47)}</g>${paw(73, 71, 29)}`;
    case 'nap':
      return `<path d="M4 70q6-8 18-5l17 9-5 9-26-2q-7-3-4-11" fill="#83a89a"/>
        <g transform="translate(1 13) rotate(-72 50 55) scale(.92)">${body}${face}${limbs}</g>
        <path data-gesture d="m65 36 7-2-4 8 7-2m2-18 10-2-6 11 10-2" stroke="var(--text-2)" stroke-width="2.6" stroke-linejoin="round" fill="none"/>`;
    case 'tea':
      return body + face + `<path d="M59 70q12-5 10 4-1 6-10 5" fill="none" stroke="#72a59b" stroke-width="3.7"/>
        <path d="M38 68q11-3 23 0l-1 12q-10 8-20 0Z" fill="#81b5a6"/><ellipse cx="49.5" cy="68" rx="11" ry="2.6" fill="#885a3e"/>
        ${paw(34, 73, -59)}${paw(66, 74, 48)}
        <path data-gesture d="M53 64q-4-3 0-6t0-6" stroke="#fff0cf" stroke-width="2.2" stroke-linecap="round" fill="none"/>`;
  }
}
function buildScene(host: HTMLElement, id: Engine, state: Oven) {
  const poses = cast[state], hot = state === 'cooking';
  host.innerHTML = `<canvas width="120" height="26"></canvas><svg viewBox="0 0 280 72" preserveAspectRatio="xMidYMax meet">
    ${luluDefs(id)}${poses.map(pose => `<g data-pose="${pose}"><g transform="scale(${hot ? .47 : .60}) translate(-50 -96)">
    ${drawLulu(id, pose)}</g></g>`).join('')}</svg>`;
  const ctx = host.querySelector('canvas')!.getContext('2d')!;
  const img = ctx.createImageData(120, 26), heat = new Uint8Array(120 * 26);
  const actors = Array.from(host.querySelectorAll<SVGGElement>('g[data-pose]'), (node, i) => {
    const bounds = node.getBBox();
    // The rotated sleeping pose has six transparent units below its visible silhouette.
    const foot = bounds.y + bounds.height - (poses[i] === 'nap' ? 6 : 0);
    return {
      node, foot, x: (i + .5) * 280 / poses.length, y: 70,
      vx: i % 2 ? -34 : 34, vy: -44 - i * 7, gesture: node.querySelector('[data-gesture]'),
    };
  });
  function fire(draw = true) {
    for (let x = 0; x < 120; x++) heat[3000 + x] = (hot ? 28 : 9) + Math.random() * (hot ? 8 : 7);
    for (let y = 0; y < 25; y++) for (let x = 0; x < 120; x++) {
      const wind = Math.floor(Math.random() * 3) - 1;
      const source = heat[(y + 1) * 120 + (x + wind + 120) % 120];
      heat[y * 120 + x] = Math.max(0, source - Math.floor(Math.random() * (hot ? 4 : 6)));
    }
    if (!draw) return;
    for (let i = 0; i < heat.length; i++) {
      const v = heat[i], off = i * 4;
      img.data[off] = Math.min(255, 120 + v * 6);
      img.data[off + 1] = 24 + v * 5;
      img.data[off + 2] = Math.max(0, (v - 20) * 8);
      img.data[off + 3] = Math.min(230, v * 8);
    }
    ctx.putImageData(img, 0, 0);
  }
  function paint(dt: number, time: number) {
    if (hot) {
      for (const a of actors) {
        a.x += a.vx * dt;
        a.vy += 120 * dt;
        a.y += a.vy * dt;
        if (a.y >= 70) { a.y = 70; a.vy = -60; }
        if (a.x <= 22 || a.x >= 258) { a.x = Math.min(258, Math.max(22, a.x)); a.vx *= -1; }
      }
      for (let i = 0; i < actors.length; i++) for (const b of actors.slice(i + 1)) {
        const a = actors[i];
        if (Math.abs(a.x - b.x) < 34 && Math.abs(a.y - b.y) < 32 && (a.x - b.x) * (a.vx - b.vx) < 0)
          [a.vx, b.vx] = [b.vx, a.vx];
      }
    }
    for (const a of actors) {
      a.node.setAttribute('transform', `translate(${a.x} ${a.y - a.foot})`);
      if (state === 'simmering') a.gesture?.setAttribute('transform', `rotate(${7 * Math.sin(time / 500 + a.x)} 38 72)`);
    }
    if (state !== 'idle') fire();
  }
  if (state !== 'idle') for (let i = 0; i < 24; i++) fire(false);
  paint(0, 0);
  return { state, host, paint, due: 0, visible: false };
}
const scenes = new Map<Engine, ReturnType<typeof buildScene>>();
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let timer = 0;
function schedule() {
  clearTimeout(timer);
  if (reduced.matches || document.hidden || tab !== 'usage') return;
  const now = performance.now();
  let next = Infinity;
  for (const scene of scenes.values()) {
    if (!scene.visible || scene.state === 'idle') continue;
    const interval = 1000 / (scene.state === 'cooking' ? 24 : 8);
    if (now >= scene.due) {
      scene.paint(interval / 1000, now);
      scene.due = now + interval;
    }
    next = Math.min(next, scene.due - now);
  }
  if (Number.isFinite(next)) timer = window.setTimeout(schedule, Math.ceil(next));
}
const observer = new IntersectionObserver(entries => {
  for (const entry of entries) {
    const scene = scenes.get((entry.target as HTMLElement).dataset.scene as Engine);
    if (scene) scene.visible = entry.isIntersecting;
  }
  schedule();
});
function syncScenes() {
  for (const id of engines) {
    const host = root.querySelector<HTMLElement>(`[data-scene="${id}"]`)!;
    const state = dash.cockpit.activity.engines[id].state;
    const prev = scenes.get(id);
    if (prev?.state === state) continue;
    const scene = buildScene(host, id, state);
    scene.visible = prev?.visible ?? false;
    scenes.set(id, scene);
    observer.observe(host);
  }
  schedule();
}

function burst(c: Cockpit) {
  const visible = filter ? [filter] : engines, hours = c.hours_24;
  const max = Math.max(1, ...hours.map(h => visible.reduce((n, id) => n + h[id], 0)));
  const marks = [0, .5, 1].map(p => `<text x="39" y="${104 - p * 90}">${compact(p * max)}</text>
    <path class="gridline" d="M44 ${101 - p * 90}h482"/>`).join('');
  const bars = hours.map((h, i) => {
    let y = 101;
    let svg = i % 6 === 0 || i === 23 ? `<text x="${50 + i * 20}" y="121" text-anchor="middle">${h.label}</text>` : '';
    for (const id of visible) {
      const height = 90 * h[id] / max;
      y -= height;
      svg += `<rect class="${id}" x="${44 + i * 20}" y="${y}" width="14" height="${height}">
        <title>${providers[id]} · ${h.label} · ${compact(h[id])} ${t('tokens')}</title></rect>`;
    }
    return svg;
  }).join('');
  return `<svg class="chart" viewBox="0 0 540 127" role="img"><title>${t('burst')} · ${t('tokens')}</title>${marks}${bars}</svg>`;
}
function heatmap(c: Cockpit) {
  const max = Math.max(1, ...c.heatmap_7x24.flatMap(d => d.hours));
  const axis = Array.from({ length: 24 }, (_, i) => `<small>${i % 6 === 0 ? i : ''}</small>`).join('');
  return `<div class="matrix"><small></small>${axis}${c.heatmap_7x24.map(d =>
    `<small>${esc(d.date)}</small>${d.hours.map((n, i) =>
      `<i style="--level:${n ? .15 + .85 * Math.sqrt(n / max) : 0}" title="${esc(d.date)} ${i}:00 · ${compact(n)} ${t('tokens')}"></i>`
    ).join('')}`).join('')}</div>`;
}
function modelTable(models: Model[]) {
  return table(['model', 'tokens', 'hit', 'amount'], models.map(m => row(m.engine + ':' + m.model, [
    cell(m.model), cell(compact(m.total)), cell(hit(m.input_cache_read_rate)), cell(m.priced ? money(m.cost) : t('unpriced'))
  ])), 'models');
}
function usage(c: Cockpit) {
  const m = c.summary, g = c.cache_diagnostics.global;
  const list = m.by_model.filter(m => !filter || m.engine === filter).sort((a, b) => (b[sort] ?? -1) - (a[sort] ?? -1));
  const groups = (filter ? [filter] : engines).map(id => `<div data-key="${id}" class="model-group">
    ${button('collapse', id, providers[id] + (closed.has(id) ? ' ▸' : ' ▾'), !closed.has(id))}
    ${closed.has(id) ? '' : modelTable(list.filter(m => m.engine === id))}</div>`).join('');
  const modes = button('group', 'yes', t('grouped'), group) + button('group', 'no', t('all'), !group);
  const sorts = ([['total', 'tokens'], ['input_cache_read_rate', 'hit'], ['cost', 'amount']] as const)
    .map(([k, label]) => button('sort', k, t(label), sort === k, t('descending', t(label)))).join('');
  const peaks = table(['time', 'tokens', 'hit', 'topModel'], c.top_peaks.map(p => row(p.slot, [
    cell(p.slot), cell(compact(p.total_tokens)), cell(hit(p.input_cache_read_rate)), cell(p.top_model)])));
  return `<div class="kpis">${kpi('total', compact(m.total_tokens), period(win))}
    ${kpi('cost', money(m.api_equiv_cost), t('priced') + ' · ' + pct(g.priced_coverage_pct))}
    ${kpi('hit', hit(g.input_cache_read_rate), t('net') + ' · ' + money(g.net_savings_usd))}</div>
    <div class="providers">${engines.map(id => card(id, c)).join('')}</div>
    <div class="columns"><div>${panel(t('burst'), burst(c), `${t('hours', 24)} · ${esc(c.timezone)}`)}
    ${panel(t('heat'), heatmap(c), `${t('weekly')} · ${esc(c.timezone)}`)}</div>
    ${panel(t('models'), group ? groups : `<nav>${sorts}</nav>${modelTable(list)}`, `<nav>${modes}</nav>`)}</div>
    ${panel(t('peak'), peaks)}`;
}
function turnChart(steps: Step[]) {
  if (!steps.length) return '';
  const max = Math.max(1, ...steps.map(s => s.total_input)), width = 450 / steps.length;
  const ticks = [0, .5, 1].map(n => `<text x="46" y="${100 - n * 80}">${compact(max * n)}</text>
    <text x="510" y="${100 - n * 80}" text-anchor="start">${n * 100}%</text>
    <path class="gridline" d="M50 ${97 - n * 80}h450"/>`).join('');
  let points = '', pen = false;
  const bars = steps.map((s, i) => {
    const x = 50 + i * width, y = 97 - 80 * s.total_input / max;
    if (s.input_cache_read_rate != null) {
      points += `${pen ? 'L' : 'M'}${x + width / 2},${97 - 80 * s.input_cache_read_rate} `;
      pen = true;
    } else pen = false;
    return `<rect class="turn-bar" x="${x}" y="${y}" width="${width * .82}" height="${97 - y}">
      <title>${t('turn')} ${s.planner_turn} · ${compact(s.total_input)} · ${hit(s.input_cache_read_rate)}</title></rect>`;
  }).join('');
  return `<svg class="chart" viewBox="0 0 560 117" role="img"><title>${t('axes')}</title>${ticks}${bars}
    <path class="hit-line" d="${points}"/><text x="52" y="114">#1</text><text x="499" y="114">#${steps.length}</text></svg>`;
}
function agHistory(ov: Overview, d: Detail | null) {
  const causeKeys: Key[] = ['first_turn', 'model_switch', 'ttl_expired', 'warm_active'];
  const causes = causeKeys.map(k => {
    const b = dash.cockpit.cache_diagnostics.ag_buckets.find(b => b.key === k);
    return row(k, [cell(t(k)), cell(compact(b?.input_tokens ?? 0)), cell(b?.calls ?? 0)]);
  });
  const sessions = ov.conversations.map(s => button('session', s.conversation_id, s.title, s.conversation_id === selected)).join('');
  const rows = d?.steps.map(s => row(String(s.planner_turn), [cell('#' + s.planner_turn), cell(s.model),
  cell(compact(s.total_input)), cell(hit(s.input_cache_read_rate)), cell(t(s.cache_drop_reason || 'pass')),
  cell(s.tools.join(', ') || '—'), cell(s.skills.join(', ') || '—')])) ?? [];
  const controls = [7, 14, 30].map(n => button('days', String(n), t('days', n), n === days)).join('');
  const tools = table(['tools', 'calls', 'errors', 'exits'], ov.tool_stats.map(v =>
    row(v.name, [cell(v.name), cell(v.calls), cell(v.errors), cell(v.nonzero_exits)])));
  const skills = table(['skills', 'activations'], ov.skill_subagent_stats.skills.map(v =>
    row(v.name, [cell(v.name), cell(v.activations)])));
  return panel(t('attribution'), table(['reason', 'uncached', 'samples'], causes), period(win)) +
    panel(t('agHistory'), `<div class="history"><aside>${sessions || t('empty')}</aside><div>
    <h3>${esc(d?.title || t('missing'))}</h3><small>${t('axes')}</small>${turnChart(d?.steps ?? [])}
    ${table(['turn', 'model', 'tokens', 'hit', 'reason', 'tools', 'skills'], rows)}
    ${sendEnabled && d && !d.error ? button('send', '', t('send')) : ''}</div></div>`, `<nav>${controls}</nav>`) +
    `<div class="columns">${panel(t('tools'), tools, [t('success') + ' ' + hit(ov.kpis.execution_success_rate),
      t('background') + ' ' + ov.kpis.background_task_count].join(' · '))}
    ${panel(t('skills'), skills, t('subagents') + ' ' + ov.skill_subagent_stats.subagent_calls)}</div>`;
}
function diagnostics(c: Cockpit) {
  const diag = c.cache_diagnostics, g = diag.global;
  const compare = engines.map(id => {
    const e = diag.by_engine[id];
    return row(id, [`<td>${button('engine', id, providers[id], engine === id)}</td>`, cell(hit(e.input_cache_read_rate)),
    cell(money(e.net_savings_usd)), cell(pct(e.priced_coverage_pct)), cell(pct(e.comparable_sample_coverage_pct))]);
  });
  const drops = diag.drops[engine].map(d => row(d.event_key, [
    engine === 'antigravity' ? `<td>${button('session', d.session_key, d.session_key)}</td>` : cell(d.session_key),
    cell(new Date(d.ts_ms).toLocaleString(lang)), cell(d.model), cell(hit(d.prev_rate)), cell(hit(d.input_cache_read_rate)),
    cell(t(d.reason)), cell(t(d.sample_kind))]));
  return `<div class="kpis">${kpi('hit', hit(g.input_cache_read_rate), period(win))}
    ${kpi('net', money(g.net_savings_usd), t('priced') + ' · ' + pct(g.priced_coverage_pct))}
    ${kpi('coverage', pct(g.comparable_sample_coverage_pct), t('counted', g.comparable_samples, g.events))}</div>` +
    panel(t('comparison'), table(['provider', 'hit', 'net', 'priced', 'coverage'], compare)) +
    panel(t('drops'), table(['session', 'time', 'model', 'previous', 'current', 'reason', 'sample_kind'], drops),
      providers[engine] + ' · ' + t('latest', 50)) +
    (engine === 'antigravity' ? agHistory(dash.overview, dash.selected_detail) : '');
}
const fieldKey = (model: string, k: Price) => JSON.stringify([model, k]);
function prices() {
  const rows = Object.entries(dash.pricing).map(([model, r]) => row(model, [cell(model), ...priceFields.map(k => {
    const fallback = k === 'cache_write_5m' ? 1.25 : k === 'cache_write_1h' ? 2 : 0;
    const value = drafts.get(fieldKey(model, k)) ?? String(r[k] ?? (r.input ?? 0) * fallback);
    return `<td><input type="number" min="0" step="any" required data-model="${esc(model)}" data-field="${k}"
      aria-label="${esc(model + ' · ' + t(k))}" value="${esc(value)}"></td>`;
  })]));
  return panel(t('prices'), table(['model', ...priceFields], rows), button('save', '', t('save')));
}

function render() {
  if (!dash) return;
  if (!document.getElementById('toolbar')) {
    root.insertAdjacentHTML('beforeend', '<div class="cockpit"><header id="toolbar"></header><div id="usage"></div>' +
      '<div id="cache"></div><div id="pricing"></div><footer id="footer"></footer></div>');
  }
  const c = dash.cockpit, coverage = c.coverage;
  const live = Date.now() - lastSuccess > 10000 ? t('stale') : coverage.archive_reader_missing ? t('archives') :
    coverage.backfilling ? t('backfill', coverage.zst_done, coverage.zst_total) : t('live');
  const tabs = (['usage', 'cache', 'pricing'] as const).map(k => button('tab', k, t(k), tab === k)).join('');
  const ranges = ['5h', '24h', '7d', '30d'].map(k => button('range', k, period(k), win === k)).join('');
  patch('toolbar', `<div class="brand"><i></i>Telemetry HUD</div><nav class="tabs">${tabs}</nav>
    <div class="settings"><nav aria-label="${t('period')}">${ranges}</nav>
    ${button('theme', '', t(theme === 'mint' ? 'dark' : 'mint'), false, t('theme'))}
    ${button('lang', '', 'EN / 中文', false, t('language'))}</div>`);
  for (const id of ['usage', 'cache', 'pricing']) document.getElementById(id)!.hidden = id !== tab;
  if (tab === 'usage') {
    patch('usage', usage(c));
    syncScenes();
  } else {
    schedule();
    patch(tab, tab === 'cache' ? diagnostics(c) : prices());
  }
  status.hidden = !notice;
  status.textContent = notice ? t(notice) : '';
  patch('footer', `<span><i></i>${esc(live)} · ${t('local')}</span>
    <span>${t('files', coverage.active_files_scanned, coverage.parse_errors)}</span>`);
}
async function call<T>(name: string, args: Record<string, unknown> = {}) {
  const result = await app.callServerTool({ name, arguments: args });
  if (result.isError || !result.structuredContent) throw Error(name);
  return result.structuredContent as T;
}
async function refreshHistory() {
  const request = ++historyRequest, target = selected, selection = detailRequest;
  const [ov, detail] = await Promise.all([call<Overview>('get_overview', { days }),
  target ? call<Detail>('get_conversation_detail', { conversation_id: target }) : Promise.resolve(null)]);
  if (request !== historyRequest) return;
  dash.overview = ov;
  if (detailRequest === selection) dash.selected_detail = detail;
}
root.addEventListener('input', event => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.dataset.model)
    drafts.set(fieldKey(input.dataset.model, input.dataset.field as Price), input.value);
});
root.addEventListener('click', async event => {
  const control = (event.target as Element).closest<HTMLElement>('[data-action]');
  if (!control) return;
  const { action, value = '' } = control.dataset;
  notice = '';
  try {
    if (action === 'lang') setLanguage(lang === 'en' ? 'zh-CN' : 'en');
    if (action === 'theme') {
      theme = theme === 'mint' ? 'dark' : 'mint';
      document.documentElement.dataset.theme = theme;
    }
    if (action === 'tab') tab = value as Tab;
    if (action === 'group') group = value === 'yes';
    if (action === 'sort') sort = value as typeof sort;
    if (action === 'collapse') closed.has(value as Engine) ? closed.delete(value as Engine) : closed.add(value as Engine);
    if (action === 'filter') filter = filter === value ? '' : value as Engine;
    if (action === 'engine') engine = value as Engine;
    if (action === 'range') {
      const request = ++rangeRequest;
      const cockpit = await call<Cockpit>('get_usage_cockpit', { window: value });
      if (request !== rangeRequest) return;
      win = value;
      dash.cockpit = cockpit;
    }
    if (action === 'days') {
      days = Number(value);
      await refreshHistory();
    }
    if (action === 'session') {
      const request = ++detailRequest;
      const d = await call<Detail>('get_conversation_detail', { conversation_id: value });
      if (request !== detailRequest) return;
      selected = value;
      dash.selected_detail = d;
    }
    if (action === 'send' && sendEnabled && dash.selected_detail) {
      const d = dash.selected_detail, drops = d.steps.filter(s => s.cache_drop_reason);
      const text = t('diagnosis', d.title, hit(d.input_cache_read_rate), drops.length,
        drops.length ? '#' + drops[0].planner_turn + ' · ' + t(drops[0].cache_drop_reason || 'other') : t('noDrop'));
      await app.sendMessage({ role: 'user', content: [{ type: 'text', text }] });
      notice = 'sent';
    }
    if (action === 'save' && !saving) {
      const invalid = root.querySelector<HTMLInputElement>('input:invalid');
      if (invalid) { invalid.focus(); notice = 'invalid'; render(); return; }
      saving = true;
      try {
        const { pricing: next } = await call<{ pricing: Pricing }>('get_pricing');
        const submitted = new Map(drafts);
        for (const [key, value] of submitted) {
          const [model, field] = JSON.parse(key) as [string, Price];
          next[model][field] = Number(value);
        }
        const result = await call<{ pricing: Pricing }>('save_pricing', { pricing: next });
        dash.pricing = result.pricing;
        for (const [key, value] of submitted) if (drafts.get(key) === value) drafts.delete(key);
        notice = 'saved';
        await poll();
      } finally { saving = false; }
    }
    if (tab === 'pricing' && action === 'tab') {
      render();
      dash.pricing = (await call<{ pricing: Pricing }>('get_pricing')).pricing;
    }
    if (tab === 'cache' && action === 'tab') { render(); await refreshHistory(); }
  } catch (error) { console.error(error); notice = 'failed'; }
  render();
});
async function poll() {
  if (!dash || busy || document.hidden) return;
  busy = true;
  const window = win, request = rangeRequest, c = dash.cockpit;
  try {
    const result = await call<{ unchanged: boolean; cockpit: Cockpit; activity: Activity }>('poll_usage_delta', {
      since_seq: c.seq, window, last_bucket_minute: c.bucket_minute
    });
    if (window !== win || request !== rangeRequest || c !== dash.cockpit) return;
    lastSuccess = Date.now();
    if (result.unchanged) c.activity = result.activity;
    else {
      dash.cockpit = result.cockpit;
      if (tab === 'cache') await refreshHistory();
    }
  } catch (error) { console.error(error); }
  finally { busy = false; render(); }
}
app.ontoolresult = result => {
  const d = result.structuredContent as unknown as Dashboard;
  if (!d?.cockpit) return;
  dash = d;
  win = d.cockpit.window;
  selected = d.selected_detail?.conversation_id ?? '';
  days = d.overview.days;
  lastSuccess = Date.now();
  render();
};
app.onhostcontextchanged = ctx => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};
reduced.addEventListener('change', schedule);
document.addEventListener('visibilitychange', () => { schedule(); if (!document.hidden) void poll(); });
app.connect().then(() => {
  sendEnabled = Boolean(app.getHostCapabilities()?.message);
  setInterval(poll, 2000);
  render();
}).catch(error => { console.error(error); status.hidden = false; status.textContent = t('bootFailed'); });
