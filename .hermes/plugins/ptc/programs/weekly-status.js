// ptc: Weekly project status in one turn: ClickUp report + stale + follow-ups + health + risk review, consolidated (args: {period: "weekly"|"daily"|"on_demand", days, include_text: true})
// Read-only: every call is a project_manager dry run. The project_manager actions run one after
// another, not in parallel(): each one syncs ClickUp into the same pm.db first.
const a = args || {};
const period = a.period || 'weekly';
const reportArgs = { action: 'report', period };
if (period === 'on_demand') reportArgs.days = a.days || 7;

const steps = [
  ['report', reportArgs],
  ['stale', { action: 'stale' }],
  ['followups', { action: 'followups' }],
  ['health', { action: 'health' }],
  ['risks', { action: 'risk_review' }],
];

const out = { period, sections: {}, errors: [] };
for (const [key, callArgs] of steps) {
  let r;
  try {
    r = await tools.project_manager(callArgs);
  } catch (e) {
    out.errors.push(`${key}: ${e.message}`);
    continue;
  }
  // Success is only an explicit success with an object result. Hermes's own refusals and errors
  // come back as {"error": "..."} with no success key, and must count as failures here.
  if (!r || typeof r !== 'object' || r.success !== true || !r.result || typeof r.result !== 'object') {
    const why = r && typeof r === 'object' ? (r.message || r.error) : r;
    out.errors.push(`${key}: ${String(why || 'no usable result').slice(0, 300)}`);
    continue;
  }
  const res = r.result;
  const s = {};
  if (res.skipped) s.skipped = res.skipped;
  if (res.counts) s.counts = res.counts;
  if (typeof res.stale === 'number') s.stale = res.stale;
  if (res.health) s.level = res.health.level;
  if (res.mapping_issues && res.mapping_issues.length) s.mapping_issues = res.mapping_issues.length;
  if (a.include_text !== false && res.text) s.text = res.text.slice(0, 3500);
  out.sections[key] = s;
}

// The headline is computed here, not by the model, so the same data always gives the same line.
const c = out.sections.report && out.sections.report.counts;
const total = c ? Object.values(c).reduce((n, v) => n + v, 0) : null; // null = unknown, not zero
out.headline = {
  health: out.sections.health && out.sections.health.level || 'unknown',
  tickets_moved: total,
  stale: out.sections.stale && typeof out.sections.stale.stale === 'number' ? out.sections.stale.stale : null,
  open_risk_review: out.sections.risks ? !out.sections.risks.skipped : null,
  failed_sections: out.errors.length,
};
return out;
