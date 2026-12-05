const messages = {
  usage: ['Usage', '用量'], cache: ['Cache diagnostics', '缓存诊断'], pricing: ['Pricing', '定价'],
  archives: ['Archive reader unavailable', '归档读取器不可用'],
  connecting: ['Connecting…', '正在连接…'], live: ['Live', '实时'], stale: ['Update delayed', '更新延迟'],
  backfill: ['Indexing archives {0}/{1}', '正在索引归档 {0}/{1}'],
  mint: ['Mint', '薄荷亮色'], dark: ['Dark', '曜石暗色'], theme: ['Switch theme', '切换主题'],
  language: ['Display language', '界面语言'], period: ['Time window', '时间范围'],
  total: ['Total tokens', 'Token 总量'], cost: ['API equivalent', 'API 等值费用'],
  hit: ['Cache hit rate', '缓存命中率'], net: ['Net cache savings', '缓存净节省'],
  coverage: ['Comparable samples', '可比较样本'], priced: ['Priced coverage', '定价覆盖率'],
  cooking: ['Cooking', '忙碌'], simmering: ['Simmering', '低活跃'], idle: ['Idle', '空闲'],
  activity: ['{0} active sessions', '{0} 个活跃会话'], share: ['{0} share', '占比 {0}'],
  reset: ['Resets in {0}', '{0} 后重置'], expired: ['Window expired', '窗口已到期'],
  remaining: ['Remaining quota', '剩余配额'], quota: ['{0} left', '{0}剩余'], noQuota: ['Quota unavailable', '暂无配额数据'],
  days: ['{0}d', '{0}天'], hours: ['{0}h', '{0}小时'], minutes: ['{0}m', '{0}分钟'],
  burst: ['Hourly usage', '每小时用量'], heat: ['Weekly activity', '一周活跃度'],
  models: ['Model breakdown', '模型明细'], model: ['Model', '模型'], provider: ['Provider', '引擎'],
  grouped: ['By provider', '按引擎'], all: ['All models', '全部模型'], tokens: ['Tokens', 'Token 数'],
  amount: ['Cost', '费用'], unpriced: ['Unpriced', '未定价'], empty: ['No records in this window', '此时段暂无记录'],
  peak: ['Peak hours', '用量高峰'], time: ['Local time', '本地时间'], topModel: ['Leading model', '主要模型'],
  comparison: ['Provider comparison', '引擎对比'], samples: ['Samples', '样本数'],
  drops: ['Recent cache drops', '近期命中率下降'], reason: ['Observation', '观察结果'],
  previous: ['Previous', '上次'], current: ['Current', '本次'], sample_kind: ['Sample type', '样本类型'],
  observed_drop: ['Observed drop', '命中率下降'], model_switch: ['Model switch', '模型切换'],
  first_turn: ['First turn', '首次调用'], warm_active: ['Warm active', '活跃期'],
  ttl_expired: ['Idle gap >5 min', '空闲超过 5 分钟'], context_spike: ['Context spike', '上下文突增'],
  other: ['Other drop', '其他下降'], turn: ['Turn', '轮次'], response: ['Response', '响应'],
  counter_delta: ['Counter delta', '累计值差分'], run_total: ['Run total', '运行汇总'],
  attribution: ['Uncached input by cause', '未命中输入归因'], uncached: ['Uncached input', '未命中输入'],
  sessions: ['Sessions', '会话'], session: ['Session', '会话'], turns: ['Turn history', '逐轮明细'],
  tools: ['Tools', '工具'], skills: ['Skills', '技能'], calls: ['Calls', '调用数'],
  errors: ['Protocol errors', '协议错误'], exits: ['Non-zero exits', '非零退出'],
  background: ['Background tasks', '后台任务'], success: ['Execution success', '执行成功率'],
  subagents: ['Subagent calls', '子代理调用'], activations: ['Activations', '激活次数'],
  send: ['Send diagnosis to chat', '将诊断发送到对话'],
  copyDiagnosis: ['Copy diagnosis', '复制诊断摘要'], copied: ['Diagnosis copied', '诊断摘要已复制'],
  copyManually: ['Clipboard unavailable. Copy the selected summary.', '无法访问剪贴板，请手动复制已选中的摘要。'],
  engineDiagnosis: ['{0} · {1}: cache hit rate {2} across {3} usage events.',
    '{0} · {1}：缓存命中率 {2}，共 {3} 条用量记录。'],
  diagnosis: ['Cache diagnosis for {0}: hit rate {1}, {2} drops. First drop: {3}.',
    '{0} 的缓存诊断：命中率 {1}，下降 {2} 次。首次下降：{3}。'],
  sent: ['Diagnosis sent', '诊断已发送'], noDrop: ['None', '无'],
  prices: ['Prices per million tokens · USD', '每百万 Token 价格 · 美元'],
  input: ['Input', '输入'], output: ['Output', '输出'], cache_read: ['Cache read', '缓存读取'],
  cache_write_5m: ['5m write', '5分钟写入'], cache_write_1h: ['1h write', '1小时写入'],
  save: ['Save prices', '保存价格'], saved: ['Prices saved', '价格已保存'],
  invalid: ['Enter a non-negative price', '请输入非负价格'], failed: ['Request failed', '请求失败'],
  retry: ['Retry', '重试'], files: ['{0} active files · {1} parse errors', '{0} 个日志文件 · {1} 个解析错误'],
  local: ['Local only', '仅本地'], agHistory: ['Antigravity session history', 'Antigravity 会话历史'],
  filter: ['Filter by {0}', '筛选 {0}'], latest: ['Latest {0}', '最近 {0} 条'],
  counted: ['{0} of {1} samples', '{1} 个样本中有 {0} 个可比较'],
  weekly: ['7 days × 24 hours', '7 天 × 24 小时'], pass: ['OK', '正常'],
  axes: ['Input tokens / cache hit rate', '输入 Token 数 / 缓存命中率'],
  engineSignal: ['Provider activity', '引擎活跃状态'], descending: ['Sort by {0}', '按{0}排序'],
  missing: ['Session unavailable', '会话不可用'], bootFailed: ['Could not connect to the host', '无法连接宿主'],
  desktopFailed: ['Could not load the local dashboard. Check the terminal and reload.', '无法加载本地看板，请查看终端并刷新页面。'],
  pet: ['🐾 Pet', '🐾 换宠物'], resetPet: ['Reset Lulu', '恢复 Lulu'],
  petSize: ['Choose an image of 15 MB or less.', '请选择不超过 15 MB 的图片。'],
  petInvalid: ['Could not read this image. Try a PNG or JPEG.', '无法读取图片，请尝试 PNG 或 JPEG。'],
  petStorage: ['Storage unavailable. This change applies to this session.', '本地存储不可用，本次更改仅在当前会话生效。'],
  cacheHit: ['Cache hit', '缓存命中'],
} as const satisfies Record<string, readonly [string, string]>;

export type Key = keyof typeof messages;
export type Lang = 'en' | 'zh-CN';
export function preference(): Lang {
  try {
    const saved = localStorage.getItem('hud.lang');
    if (saved === 'en' || saved === 'zh-CN') return saved;
  } catch { /* Sandboxed hosts can disable storage. */ }
  return navigator.language.startsWith('zh') ? 'zh-CN' : 'en';
}
export let lang = preference();
export function setLanguage(next: Lang) {
  lang = next;
  document.documentElement.lang = lang;
  try { localStorage.setItem('hud.lang', lang); } catch { /* Session preference remains active. */ }
}
export function t(key: Key, ...args: (string | number)[]) {
  return messages[key][lang === 'en' ? 0 : 1].replace(/\{(\d+)\}/g, (_, n) => String(args[+n]));
}
