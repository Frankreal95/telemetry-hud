import { App, applyDocumentTheme, applyHostStyleVariables } from '@modelcontextprotocol/ext-apps';
import { loadPet, makePet, savePet, validPet } from './pet';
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
type Quota = { window_minutes: number | null; used_percent: number | null; resets_at: number | null };
type Cockpit = {
  seq: number; window: string; bucket_minute: number; timezone: string; activity: Activity;
  coverage: { archive_reader_missing: boolean; backfilling: boolean; active_files_scanned: number; parse_errors: number; zst_total: number; zst_done: number };
  summary: { total_tokens: number; api_equiv_cost: number; by_engine: Record<Engine, Stats>; by_model: Model[] };
  burn_tokens_per_min: Record<Engine, number>;
  hours_24: (Record<Engine, number> & { total: number; label: string })[];
  heatmap_7x24: { date: string; hours: number[] }[];
  top_peaks: { slot: string; total_tokens: number; input_cache_read_rate: number | null; top_model: string }[];
  codex_rate_limit: Quota & { sampled_at: string; secondary?: Quota };
  claude_rate_limit: {
    five_hour_percent: number | null; seven_day_percent: number | null; five_hour_resets_at: number;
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
const desktopToken = (window as Window & { __TELEMETRY_DESKTOP_TOKEN__?: string }).__TELEMETRY_DESKTOP_TOKEN__ ?? '';
const app = desktopToken ? null : new App({ name: 'Telemetry HUD', version: '3.1.0' }, {});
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
function reset(at: number | null) {
  if (!at) return '';
  const seconds = at - Date.now() / 1000;
  if (seconds <= 0) return t('expired');
  const minutes = Math.ceil(seconds / 60);
  const duration = minutes >= 1440 ? `${t('days', Math.floor(minutes / 1440))} ${t('hours', Math.floor(minutes / 60) % 24)}` :
    minutes >= 60 ? `${t('hours', Math.floor(minutes / 60))} ${t('minutes', minutes % 60)}` : t('minutes', minutes);
  return t('reset', duration);
}
function quota(id: Engine, c: Cockpit) {
  const cx = c.codex_rate_limit, cc = c.claude_rate_limit;
  function remaining(used: number | null, at: number | null, sample: string) {
    return sample && sample !== 'N/A' && used != null && used >= 0 && used <= 100 &&
      (!at || at > Date.now() / 1000) ? 100 - used : null;
  }
  let left: number | null = null, minutes = 0, sub = '', detail = '';
  if (id === 'codex') {
    const windows = [cx, ...(cx.secondary ? [cx.secondary] : [])];
    const available = (q: Quota) => q.window_minutes != null && q.window_minutes > 0 &&
      remaining(q.used_percent, q.resets_at, cx.sampled_at) != null;
    const q = windows.find(w => w.window_minutes === 10080) ?? windows.find(available) ?? cx;
    if (q.window_minutes && q.window_minutes > 0) {
      left = remaining(q.used_percent, q.resets_at, cx.sampled_at);
      minutes = q.window_minutes;
    }
    sub = reset(q.resets_at);
  } else if (id === 'claude') {
    left = remaining(cc.five_hour_percent, cc.five_hour_resets_at, cc.sampled_at);
    minutes = 300;
    const week = remaining(cc.seven_day_percent, cc.seven_day_resets_at, cc.sampled_at);
    sub = t('quota', t('days', 7)) + ' · ' + pct(week).replace('.0%', '%');
    detail = [sub, reset(cc.seven_day_resets_at)].filter(Boolean).join(' · ');
  } else {
    sub = t('share', pct(c.summary.total_tokens ? 100 * c.summary.by_engine[id].total / c.summary.total_tokens : null));
  }
  const circle = '<circle cx="18" cy="18" r="15" fill="none" stroke-width="4"';
  const color = left != null && left <= 10 ? '#b44935' : left != null && left <= 25 ? '#b7791f' : 'var(--signal)';
  const windowKey = minutes % 1440 === 0 ? 'days' : minutes % 60 === 0 ? 'hours' : 'minutes';
  const [divisor, suffix] = ({ days: [1440, 'D'], hours: [60, 'H'], minutes: [1, 'M'] } as const)[windowKey];
  const length = minutes / divisor, label = left == null ? '—' : length + suffix;
  const tooltip = left == null ? t('noQuota') : t('remaining') + ' · ' + t(windowKey, length) + ' · ' + pct(left);
  const ring = `<span class="quota" title="${tooltip}"><svg viewBox="0 0 36 36" width="34" height="34" role="img">
    <title>${tooltip}</title>${circle} stroke="var(--line)" ${left == null ? 'stroke-dasharray="2 3"' : ''}/>
    ${left == null ? '' : `${circle} stroke="${color}" pathLength="100" stroke-dasharray="${left} 100" transform="rotate(-90 18 18)"/>`}
    <text x="18" y="18" dy=".35em" text-anchor="middle">${left == null ? '—' : Math.round(left) + '%'}</text></svg>
    <small>${label}</small></span>`;
  return { ring, sub, detail };
}
function battery(rate: number | null) {
  const segments = Array.from({length: 10}, (_, i) => {
    const x = 3 + i * 5.65, fill = Math.max(0, Math.min(1, (rate ?? 0) * 10 - i));
    return `<rect x="${x}" width="4.6" height="10" fill="var(--line)"/>
      <rect x="${x}" width="${4.6 * fill}" height="10" fill="var(--signal)"/>`;
  });
  return `<span class="battery"><svg width="64" height="16" viewBox="0 0 64 16" role="img">
    <title>${t('hit')} · ${hit(rate)}</title><rect x=".5" y=".5" width="59" height="15" rx="3" fill="none" stroke="var(--muted)"/>
    <rect x="61" y="5" width="3" height="6" rx="1" fill="var(--muted)"/><g transform="translate(0 3)">${segments.join('')}</g>
    </svg><span class="pct">${hit(rate)}</span><small>${t('cacheHit')}</small></span>`;
}
function card(id: Engine, c: Cockpit) {
  const e = c.summary.by_engine[id], rate = e.input_cache_read_rate, activity = c.activity.engines[id];
  const { ring, sub, detail } = quota(id, c);
  return `<button class="provider ${id}" data-key="${id}" data-action="filter" data-value="${id}"
    aria-pressed="${filter === id}" title="${t('filter', providers[id])}">
    <span class="stage" data-scene="${id}" aria-hidden="true"></span>
    <span class="provider-heading"><b>${providers[id]}</b><small title="${t('activity', activity.active_sessions)}">${t(activity.state)}</small></span>
    <span class="hero"><strong>${compact(e.total)}</strong><span class="sub" title="${detail || sub}">${sub}</span></span>
    <span class="gauges">${battery(rate)}${ring}</span></button>`;
}

const cast = { cooking: ['peace', 'chef', 'hot-feet', 'tumble'], simmering: ['notebook', 'stir'], idle: ['tea', 'nap'] } as const;
type Pose = typeof cast[Oven][number];
interface Mascot {
  defs(id: string): string;
  draw(id: string, pose: Pose): string;
}
const lulu: Mascot = { defs: () => '', draw: (_, pose) => `<use href="#pose-${pose}"/>` };
function sticker(url: string): Mascot {
  if (!validPet(url)) throw Error('Invalid sticker');
  return {
    defs: id => `<clipPath id="${id}-cut"><rect x="1" y="1" width="94" height="94" rx="22"/></clipPath>
      <image id="${id}-pet" href="${url}" width="96" height="96" clip-path="url(#${id}-cut)"/>`,
    draw: id => `<use href="#${id}-pet"/>`
  };
}
const savedPet = loadPet();
let mascot = savedPet ? sticker(savedPet) : lulu, petRequest = 0;
function buildScene(host: HTMLElement, id: Engine, state: Oven) {
  const poses = cast[state], hot = state === 'cooking';
  host.innerHTML = `<span class="hearth ${state}"><svg class="pedestal" viewBox="0 0 192 72" preserveAspectRatio="none"><defs class="art"></defs>
    ${hot ? `<defs><radialGradient id="${id}-hearth"><stop stop-color="var(--heart)"/><stop offset="1" stop-color="var(--well)"/></radialGradient></defs>` : ''}
    <ellipse cx="96" cy="51" rx="93" ry="19" fill="var(--edge)"/>
    <ellipse cx="96" cy="46" rx="93" ry="20" fill="var(--deck)" stroke="var(--rim)"/>
    <ellipse cx="96" cy="46" rx="80" ry="16" fill="none" stroke="var(--rim)" stroke-opacity=".8"/>
    ${hot ? `<ellipse cx="96" cy="48" rx="32" ry="8" fill="url(#${id}-hearth)" stroke="var(--rim)"/>` : ''}</svg>
    ${hot ? '<canvas width="32" height="26"></canvas>' : ''}
    ${poses.map(pose => `<svg data-pose="${pose}" viewBox="-4 -7 108 108"><g class="bob"></g></svg>`).join('')}</span>`;
  const ctx = host.querySelector('canvas')?.getContext('2d');
  const img = ctx?.createImageData(32, 26), heat = new Uint8Array(img ? 32 * 26 : 0);
  const actors = Array.from(host.querySelectorAll<SVGSVGElement>('[data-pose]'));
  function dress(art: Mascot) {
    host.querySelector('.art')!.innerHTML = art.defs(id);
    actors.forEach((node, i) => { node.querySelector('.bob')!.innerHTML = art.draw(id, poses[i]); });
  }
  dress(mascot);
  function fire(draw = true) {
    if (!ctx || !img) return;
    for (let x = 0; x < 32; x++) {
      const fuel = Math.sin(Math.PI * x / 31) * (.84 + .16 * Math.cos(x * .7));
      heat[800 + x] = fuel * (32 + Math.random() * 14);
    }
    for (let i = 0; i < 800; i++) {
      if (i % 32 === 0 || i % 32 === 31) continue; // Keep the outer columns transparent.
      const source = i + 32 + Math.floor(Math.random() * 3) - 1;
      heat[i] = Math.max(0, heat[source] - 1 - Math.floor(Math.random() * 2));
    }
    if (!draw) return;
    for (let i = 0; i < heat.length; i++) {
      const v = heat[i], off = i * 4;
      img.data[off] = Math.min(255, 185 + v * 5);
      img.data[off + 1] = 34 + v * 5;
      img.data[off + 2] = Math.max(0, (v - 20) * 8);
      img.data[off + 3] = Math.min(255, v * 24);
    }
    ctx.putImageData(img, 0, 0);
  }
  let phase = Math.PI / 9;
  function paint(dt: number, speed: number) {
    phase = (phase + dt * speed) % (2 * Math.PI);
    actors.forEach((node, i) => {
      const angle = hot ? phase + i * Math.PI / 2 : i ? .35 : Math.PI + .35;
      const depth = Math.sin(angle), x = 39 * Math.cos(angle);
      const scale = depth < 0 ? .85 + .10 * depth : .95 + .15 * depth;
      node.style.transform = `translate(${x}cqw, ${15 * depth}px) scale(${scale})`;
      node.style.zIndex = depth < 0 ? '1' : '3';
    });
    if (ctx) fire();
  }
  if (ctx) for (let i = 0; i < 25; i++) fire(false);
  paint(0, 0);
  return { state, paint, dress, host, mascot, speed: 0, due: 0, visible: false };
}
const scenes = new Map<Engine, ReturnType<typeof buildScene>>();
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let timer = 0;
function schedule() {
  clearTimeout(timer);
  const paused = reduced.matches || document.hidden || tab !== 'usage';
  const now = performance.now();
  let next = Infinity;
  for (const scene of scenes.values()) {
    const running = scene.visible && !paused;
    scene.host.style.setProperty('--motion', running ? 'running' : 'paused');
    if (!running) { scene.due = 0; continue; }
    if (scene.state !== 'cooking') continue;
    const interval = 1000 / 24;
    if (now >= scene.due) {
      const elapsed = scene.due ? now - scene.due + interval : 0;
      scene.paint(elapsed / 1000, scene.speed);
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
    let scene = scenes.get(id);
    if (scene?.state !== state) {
      const visible = scene?.visible ?? false;
      scene = buildScene(host, id, state);
      scene.visible = visible;
      scenes.set(id, scene);
      observer.observe(host);
    }
    if (scene.mascot !== mascot) {
      scene.dress(mascot);
      scene.mascot = mascot;
    }
    scene.speed = .9 + 2.5 * Math.min(1, Math.sqrt(dash.cockpit.burn_tokens_per_min[id] / 120_000));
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
    ${sendEnabled && d && !d.error ? button('send', '', t(app ? 'send' : 'copyDiagnosis')) : ''}</div></div>`, `<nav>${controls}</nav>`) +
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
      providers[engine] + ' · ' + t('latest', 50) +
      (desktopToken && (engine !== 'antigravity' || !dash.selected_detail || dash.selected_detail.error)
        ? ' ' + button('send', '', t('copyDiagnosis')) : '')) +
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
    <label class="btn" data-key="pet">${t('pet')}<input type="file" accept="image/*" id="pet"></label>
    ${mascot === lulu ? '' : button('resetPet', '', t('resetPet'))}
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
// The dashboard snapshot also carries the current rates. Keep the HTTP allowlist small.
const desktopNames: Record<string, string> = {
  get_pricing: 'open_dashboard', save_pricing: 'update_pricing', poll_usage_delta: 'poll_cockpit'
};
async function desktopTool(name: string, args: Record<string, unknown>): Promise<{ structuredContent: unknown; isError?: boolean }> {
  const response = await fetch('/api/tool/' + (desktopNames[name] ?? name), {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Telemetry-Token': desktopToken },
    body: JSON.stringify(args)
  });
  if (!response.ok) throw Error(name + ' (HTTP ' + response.status + ')');
  const data = await response.json();
  if (!data.ok) throw Error(name);
  return { structuredContent: data.result };
}
async function call<T>(name: string, args: Record<string, unknown> = {}) {
  const result = app ? await app.callServerTool({ name, arguments: args }) : await desktopTool(name, args);
  if (result.isError || !result.structuredContent) throw Error(name);
  return result.structuredContent as T;
}
async function copyDiagnosis(text: string): Promise<Key> {
  try {
    await navigator.clipboard.writeText(text);
    return 'copied';
  } catch {
    // Keep the summary selectable when browser clipboard permissions are disabled.
    const field = document.createElement('textarea');
    field.id = 'manual-diagnosis';
    field.readOnly = true;
    field.value = text;
    field.setAttribute('aria-label', t('copyDiagnosis'));
    status.after(field);
    field.focus();
    field.select();
    return 'copyManually';
  }
}
async function refreshHistory() {
  const request = ++historyRequest, target = selected, selection = detailRequest;
  const [ov, detail] = await Promise.all([call<Overview>('get_overview', { days }),
  target ? call<Detail>('get_conversation_detail', { conversation_id: target }) : Promise.resolve(null)]);
  if (request !== historyRequest) return;
  dash.overview = ov;
  if (detailRequest === selection) dash.selected_detail = detail;
}
root.addEventListener('change', async event => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || input.id !== 'pet') return;
  const file = input.files?.[0], request = ++petRequest;
  input.value = '';
  if (!file) return;
  if (file.size > 15 * 1024 * 1024) notice = 'petSize';
  else try {
    const url = await makePet(file);
    if (request !== petRequest) return;
    mascot = sticker(url);
    notice = savePet(url);
  } catch { if (request === petRequest) notice = 'petInvalid'; }
  render();
});
root.addEventListener('input', event => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.dataset.model)
    drafts.set(fieldKey(input.dataset.model, input.dataset.field as Price), input.value);
});
root.addEventListener('click', async event => {
  const control = (event.target as Element).closest<HTMLElement>('[data-action]');
  if (!control) return;
  document.getElementById('manual-diagnosis')?.remove();
  const { action, value = '' } = control.dataset;
  notice = '';
  try {
    if (action === 'resetPet') {
      ++petRequest;
      mascot = lulu;
      notice = savePet(null);
      document.getElementById('pet')?.focus();
    }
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
    if (action === 'send' && sendEnabled) {
      const d = engine === 'antigravity' ? dash.selected_detail : null;
      let text: string;
      if (d && !d.error) {
        const drops = d.steps.filter(s => s.cache_drop_reason);
        text = t('diagnosis', d.title, hit(d.input_cache_read_rate), drops.length,
          drops.length ? '#' + drops[0].planner_turn + ' · ' + t(drops[0].cache_drop_reason || 'other') : t('noDrop'));
      } else {
        const stats = dash.cockpit.cache_diagnostics.by_engine[engine];
        text = t('engineDiagnosis', providers[engine], period(win), hit(stats.input_cache_read_rate), stats.events);
      }
      if (app) {
        await app.sendMessage({ role: 'user', content: [{ type: 'text', text }] });
        notice = 'sent';
      } else notice = await copyDiagnosis(text);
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
function loadDashboard(d: Dashboard) {
  if (!d?.cockpit) return;
  dash = d;
  win = d.cockpit.window;
  selected = d.selected_detail?.conversation_id ?? '';
  days = d.overview.days;
  lastSuccess = Date.now();
  render();
}
reduced.addEventListener('change', schedule);
document.addEventListener('visibilitychange', () => { schedule(); if (!document.hidden) void poll(); });
async function start() {
  if (app) {
    app.ontoolresult = result => loadDashboard(result.structuredContent as unknown as Dashboard);
    app.onhostcontextchanged = ctx => {
      if (ctx.theme) applyDocumentTheme(ctx.theme);
      if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
    };
    await app.connect();
    sendEnabled = Boolean(app.getHostCapabilities()?.message);
    render();
  } else {
    sendEnabled = true;
    loadDashboard(await call<Dashboard>('open_dashboard'));
  }
  setInterval(poll, 2000);
}
start().catch(error => {
  console.error(error);
  status.hidden = false;
  status.textContent = t(app ? 'bootFailed' : 'desktopFailed');
});
