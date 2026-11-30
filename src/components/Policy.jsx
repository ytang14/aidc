import { Sparkles, CalendarClock, TrendingUp, TrendingDown } from "lucide-react";
import { Card, CardHeader } from "@/components/ui/card";
import { RegionBadge, Badge } from "@/components/ui/badge";
import { REGION, keyOf, famOf } from "@/lib/data";
import { cn, f2, pct } from "@/lib/utils";

/* 政策时间线（public/data/policy.json）：refresh.py 每天单独检索，按条目 id 累积。
   P.today.new / P.today.updated 是当天新增和有进展的条目 id。 */

const DIR = { tighten: ["收紧", "text-bad"], loosen: ["放松", "text-good"], neutral: ["中性", "text-muted"] };
const href = (u) => (typeof u === "string" && u.startsWith("https://") ? u : undefined);
const shanghaiToday = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
const daysUntil = (d, from) => Math.round((Date.parse(`${d}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 864e5);
const tagOf = (r, P) => (!P || !r.id ? null : (P.today?.new || []).includes(r.id) ? "new" : (P.today?.updated || []).includes(r.id) ? "upd" : null);

function Source({ x }) {
  const u = href(x.url);
  if (u) return <a href={u} target="_blank" rel="noopener" className="text-ink-2 underline-offset-2 hover:underline">{x.source || "来源"}</a>;
  return x.source ? <span className="text-muted">{x.source}（未附链接）</span> : null;
}

/* 当天的刷新跳过政策检索时，P.day 会落后于最新存档日：这时不把上一期的「新」「进展」当成今天的 */
export function policyOf(M) {
  const P = M.P;
  if (!P) return null;
  const lastDay = M.HIST.map((h) => h._day).sort().pop() || "";
  if (!lastDay || P.day >= lastDay) return P;
  return { ...P, today: { new: [], updated: [], note: "今天的刷新没有更新政策时间线，下面是最近的条目。" } };
}

export function PolicyRow({ r, P }) {
  const [label, tone] = DIR[r.direction] || DIR.neutral;
  const tag = tagOf(r, P);
  return (
    <div className="grid gap-1 py-3 sm:grid-cols-[96px_1fr] sm:gap-4">
      <div className="num text-xs text-muted">{r.date}</div>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2 font-medium">
          {tag && <Badge className={tag === "new" ? "bg-ink text-panel" : "bg-panel-2 text-ink"}>{tag === "new" ? "新" : "进展"}</Badge>}
          <RegionBadge region={r.jurisdiction} label={REGION[r.jurisdiction] || r.jurisdiction} />{r.title}
          <span className={cn("text-[11px]", tone)}>{label}</span>
        </div>
        <p className="mt-1 max-w-[80ch] text-[13px] text-ink-2">{r.summary}</p>
        {r.update_note && <p className="mt-1 max-w-[80ch] text-[13px] text-ink">进展（{r.last_update}）：{r.update_note}</p>}
        <p className="mt-1 max-w-[80ch] text-[13px] text-ink-2">影响：{r.impact} · <Source x={r} /></p>
      </div>
    </div>
  );
}

/* 代表价对比上一期存档。只比同一来源的行，换了口径或沿用上期的不算异动 */
function priceMoves(M) {
  const days = [...M.HIST].sort((a, b) => a._day.localeCompare(b._day));
  if (days.length < 2) return [];
  const cur = days[days.length - 1], prev = days[days.length - 2];
  const out = [];
  for (const r of cur.rental || []) {
    const key = r.gpu_key || keyOf(r.gpu);
    const p = (prev.rental || []).find((x) => x.region === r.region && (x.gpu_key || keyOf(x.gpu)) === key);
    if (!p || !p.price || !r.price || p.unit !== r.unit) continue;
    if (String(r.note || "").startsWith("（沿用上期）")) continue;
    const fa = famOf(r.source), fb = famOf(p.source);
    if (fa !== fb || (!fa && r.source !== p.source)) continue;
    const ch = r.price / p.price - 1;
    if (Math.abs(ch) >= 0.03) out.push({ region: r.region, gpu: key || r.gpu, ch, price: r.price, cur: r.unit.startsWith("CNY") ? "¥" : "$" });
  }
  return out.sort((a, b) => Math.abs(b.ch) - Math.abs(a.ch)).slice(0, 4);
}

export function WhatsNew({ M }) {
  const P = policyOf(M);
  if (!P) return null;
  const today = shanghaiToday();
  const byId = new Map(P.items.map((x) => [x.id, x]));
  const pick = (ids) => (ids || []).map((id) => byId.get(id)).filter(Boolean);
  const fresh = pick(P.today?.new), upd = pick(P.today?.updated);
  const recent = [...P.items].sort((a, b) => b.date.localeCompare(a.date)).slice(0, 2);
  const cal = (P.calendar || []).filter((c) => c.date >= today).sort((a, b) => a.date.localeCompare(b.date)).slice(0, 5);
  const moves = priceMoves(M);
  const note = P.today?.note || "今天没有新的政策动态。";
  return (
    <Card>
      <CardHeader icon={Sparkles} title="今日新增" desc={`政策与监管每天单独检索一次，只收带链接的条目。时间线更新到 ${P.day}。`}
        right={<span className="num rounded-md bg-panel-2 px-2 py-0.5 text-xs text-ink-2">新增 {fresh.length} · 进展 {upd.length}</span>} />
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <div className="min-w-0">
          {fresh.length + upd.length > 0 ? (
            <div className="divide-y divide-line">{[...fresh, ...upd].map((r) => <PolicyRow key={r.id} r={r} P={P} />)}</div>
          ) : (
            <>
              <p className="text-sm text-ink-2">{note}</p>
              {recent.length > 0 && <p className="mt-3 text-[11px] font-medium text-muted">时间线上最近两条</p>}
              <div className="divide-y divide-line">{recent.map((r) => <PolicyRow key={r.id} r={r} P={null} />)}</div>
            </>
          )}
        </div>
        <div className="grid content-start gap-5">
          <div>
            <h3 className="flex items-center gap-2 text-xs font-medium text-muted"><CalendarClock className="size-3.5" aria-hidden />接下来的日期</h3>
            {cal.length ? (
              <ul className="mt-2 grid gap-2.5">
                {cal.map((c, i) => { const n = daysUntil(c.date, today); return (
                  <li key={i} className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-3 text-[13px]">
                    <span className="num text-ink-2">{c.date.slice(5)}<span className="block text-[11px] text-muted">{n <= 0 ? "今天" : `${n} 天后`}</span></span>
                    <span className="min-w-0"><a href={href(c.url)} target="_blank" rel="noopener" className="font-medium hover:underline">{c.title}</a>
                      {c.why && <span className="block text-xs text-ink-2">{c.why}</span>}</span>
                  </li>); })}
              </ul>
            ) : <p className="mt-2 text-[13px] text-ink-2">暂时没有已确定日期的事项。</p>}
          </div>
          <div>
            <h3 className="text-xs font-medium text-muted">租赁代表价异动（对比上一期，同一来源）</h3>
            {moves.length ? (
              <ul className="mt-2 grid gap-1.5">
                {moves.map((m, i) => { const up = m.ch > 0, Icon = up ? TrendingUp : TrendingDown; return (
                  <li key={i} className="flex items-center justify-between gap-3 text-[13px]">
                    <span className="flex min-w-0 items-center gap-2"><RegionBadge region={m.region} label={REGION[m.region]} /><span className="font-medium">{m.gpu}</span></span>
                    <span className={cn("num flex items-center gap-1 whitespace-nowrap", up ? "text-[var(--k-red)]" : "text-[var(--k-green)]")}>
                      <Icon className="size-3.5" aria-hidden />{pct(m.ch)}<span className="text-ink-2">至 {m.cur}{f2(m.price)}</span></span>
                  </li>); })}
              </ul>
            ) : <p className="mt-2 text-[13px] text-ink-2">代表价变动都在 3% 以内。</p>}
          </div>
        </div>
      </div>
    </Card>
  );
}
