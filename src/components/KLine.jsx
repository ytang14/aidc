import { useMemo } from "react";
import { Tip } from "@/components/ui/tooltip";
import { candles, GRAN } from "@/lib/data";
import { f2, pct } from "@/lib/utils";

const W = 132, H = 34;
const label = (b, g) => (g === "m" ? b.replace("-", " 年 ").replace(/^(\d{4}) 年 0?(\d+)$/, "$1 年 $2 月") : g === "w" ? `${b.slice(5)} 周` : b.slice(5));

/* 单行迷你 K 线。up = 涨的颜色（红涨绿跌 / 绿涨红跌可切换） */
export function KLine({ M, region, gpu, g, redUp, inUSD = true }) {
  const { pts, fam, unit } = useMemo(() => M.pricePoints(region, gpu, inUSD), [M, region, gpu, inUSD]);
  const end = String(M.D.updated_at || "").slice(0, 10);
  const cs = useMemo(() => candles(pts, g, end), [pts, g, end]);
  const real = cs.filter((c) => !c.empty);
  if (!real.length) return <span className="text-[11px] text-muted">暂无存档</span>;

  const up = redUp ? "var(--k-red)" : "var(--k-green)", dn = redUp ? "var(--k-green)" : "var(--k-red)";
  const lo = Math.min(...real.map((c) => c.l)), hi = Math.max(...real.map((c) => c.h));
  // 纵轴至少覆盖 ±6%，避免 0.1% 的波动被放大成满格
  const mid = (hi + lo) / 2, span = Math.max(hi - lo, mid * 0.12) * 1.08, y0 = mid - span / 2, y1 = mid + span / 2;
  const Y = (v) => 2 + (1 - (v - y0) / (y1 - y0)) * (H - 4);
  const slot = W / Math.max(cs.length, 8), bw = Math.max(2, Math.min(7, slot * 0.62));
  const x0 = W - cs.length * slot;
  const sym = unit && String(unit).startsWith("CNY") ? "¥" : "$";
  const lastC = real[real.length - 1], first = real[0];
  const tot = first.o ? lastC.c / first.o - 1 : null;
  const col = (c) => (c.c > c.o ? up : c.c < c.o ? dn : "var(--ink-2)");

  const tip = (
    <div className="space-y-1.5">
      <div className="font-semibold">{gpu} · {region === "US" ? "美国" : "中国"} · 现货 {GRAN[g].label} K 线</div>
      <table className="num w-full text-[11px]">
        <thead><tr className="text-muted"><th className="pr-2 text-left font-normal">周期</th><th className="px-1 text-right font-normal">开</th><th className="px-1 text-right font-normal">高</th><th className="px-1 text-right font-normal">低</th><th className="px-1 text-right font-normal">收</th><th className="pl-1 text-right font-normal">涨跌</th></tr></thead>
        <tbody>
          {real.slice(-8).reverse().map((c) => (
            <tr key={c.b}>
              <td className="pr-2 whitespace-nowrap">{label(c.b, g)}{c.pts.some((p) => p.derived) ? "*" : ""}{c.n > 1 ? <span className="text-muted"> ·{c.n}</span> : null}</td>
              <td className="px-1 text-right">{f2(c.o)}</td><td className="px-1 text-right">{f2(c.h)}</td><td className="px-1 text-right">{f2(c.l)}</td><td className="px-1 text-right font-medium">{f2(c.c)}</td>
              <td className="pl-1 text-right" style={{ color: c.chg == null ? undefined : col(c) }}>{c.chg == null ? "—" : pct(c.chg)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="text-ink-2">
        {sym === "$" ? "USD" : "CNY"} / GPU·小时{region === "CN" && inUSD ? "，按当日中间价折算" : ""}。来源：{fam || "看板代表价"}，只取同一来源的点，换源的日子不计入。
        {pts[0] && <> 数据从 {pts[0].date} 开始，看板存档从 2026-11-24 开始，更早的是来源公布的月度值{real.some((c) => c.pts.some((p) => p.derived)) ? "（* 为按环比反推）" : ""}。</>}
      </div>
      <div className="text-muted">每期只有一次快照（2027 年 1 月起每周一期）：开盘取上一周期收盘，高低为周期内快照极值，「·n」为周期内快照数。空位表示该周期没有数据。</div>
    </div>
  );

  return (
    <Tip content={tip}>
      <div className="inline-flex cursor-default flex-col items-start gap-0.5" tabIndex={0}>
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} className="block overflow-visible" aria-label={`${gpu} ${GRAN[g].label} K 线`}>
          <line x1="0" x2={W} y1={H - 0.5} y2={H - 0.5} stroke="var(--grid)" />
          {cs.map((c, i) => {
            if (c.empty) return null;
            const cx = x0 + i * slot + slot / 2, color = col(c);
            const top = Y(Math.max(c.o, c.c)), bot = Y(Math.min(c.o, c.c));
            return (
              <g key={c.b}>
                <line x1={cx} x2={cx} y1={Y(c.h)} y2={Y(c.l)} stroke={color} strokeWidth="1" />
                <rect x={cx - bw / 2} y={top} width={bw} height={Math.max(1.2, bot - top)} rx="0.6" fill={color} opacity={c.c === c.o ? 0.7 : 1} />
              </g>
            );
          })}
        </svg>
        <div className="num text-[10px] leading-none text-muted">
          {real.length} 根{tot != null && real.length > 1 ? <> · <span style={{ color: tot > 0 ? up : tot < 0 ? dn : undefined }}>{pct(tot)}</span></> : ""}
        </div>
      </div>
    </Tip>
  );
}
