"use client";

import { useEffect, useRef } from "react";
import {
  Chart,
  LineController,
  LineElement,
  PointElement,
  LinearScale,
  CategoryScale,
  Filler,
  Tooltip,
  Legend,
  type ChartConfiguration,
} from "chart.js";

import { Card, Empty } from "./Cards";
import { fmtDate, pnlSgn } from "@/lib/format";
import type { Trade } from "@/lib/types";

Chart.register(
  LineController,
  LineElement,
  PointElement,
  LinearScale,
  CategoryScale,
  Filler,
  Tooltip,
  Legend,
);

interface Props {
  trades: Trade[];
  activePair: string;
}

export default function EquityChart({ trades, activePair }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const chartRef = useRef<Chart | null>(null);

  const closed = [...trades]
    .filter((t) => t.closed_at && t.pnl_pct != null)
    .sort(
      (a, b) =>
        new Date(a.closed_at ?? 0).getTime() -
        new Date(b.closed_at ?? 0).getTime(),
    );

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    if (chartRef.current) {
      chartRef.current.destroy();
      chartRef.current = null;
    }
    if (!closed.length) return;

    let cum = 0;
    const labels: string[] = [];
    const data: number[] = [];
    const colors: string[] = [];
    closed.forEach((t) => {
      cum += t.pnl_pct ?? 0;
      labels.push(fmtDate(t.closed_at));
      data.push(+cum.toFixed(4));
      colors.push(cum >= 0 ? "rgba(34,197,94,.8)" : "rgba(239,68,68,.8)");
    });
    const last = data[data.length - 1] ?? 0;

    const config: ChartConfiguration<"line"> = {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Cumulative PnL%",
            data,
            borderColor: last >= 0 ? "#22c55e" : "#ef4444",
            borderWidth: 2,
            pointRadius: closed.length > 50 ? 0 : 2,
            pointHoverRadius: 5,
            pointBackgroundColor: colors,
            fill: true,
            backgroundColor: (c) => {
              const ctx = c.chart.ctx;
              const g = ctx.createLinearGradient(0, 0, 0, 240);
              if (last >= 0) {
                g.addColorStop(0, "rgba(34,197,94,.18)");
                g.addColorStop(1, "rgba(34,197,94,0)");
              } else {
                g.addColorStop(0, "rgba(239,68,68,.18)");
                g.addColorStop(1, "rgba(239,68,68,0)");
              }
              return g;
            },
            tension: 0.35,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "#12151d",
            borderColor: "#1e2330",
            borderWidth: 1,
            titleColor: "#94a3b8",
            bodyColor: "#e2e8f0",
            callbacks: { label: (c) => " " + pnlSgn(Number(c.raw), 3) },
          },
        },
        scales: {
          x: {
            grid: { color: "#1e233055" },
            ticks: { color: "#475569", maxTicksLimit: 8, font: { size: 10 } },
          },
          y: {
            grid: { color: "#1e233055" },
            ticks: {
              color: "#475569",
              font: { size: 10 },
              callback: (v) => pnlSgn(Number(v), 2),
            },
          },
        },
      },
    };

    chartRef.current = new Chart(canvas, config);

    return () => {
      chartRef.current?.destroy();
      chartRef.current = null;
    };
    // Re-render when the underlying data shape changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(closed.map((t) => [t.closed_at, t.pnl_pct]))]);

  const meta =
    closed.length +
    (activePair === "ALL" ? " trades · all pairs" : ` trades · ${activePair}`);

  return (
    <Card title="Equity Curve" meta={meta}>
      <div className="h-[240px] relative">
        {closed.length ? (
          <canvas ref={canvasRef} />
        ) : (
          <Empty>No closed trades for this filter</Empty>
        )}
      </div>
    </Card>
  );
}
