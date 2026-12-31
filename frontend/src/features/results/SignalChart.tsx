import { useEffect, useRef } from "react";
import uPlot from "uplot";

import type { SignalSeries } from "../../api/types";

const TRACE_COLORS = ["#0891b2", "#4f46e5", "#0f9f6e", "#d97706"];

interface SignalChartProps {
  series: SignalSeries;
}

/** Render one high-density EGM trace with Canvas rather than WebGL. */
export function SignalChart({ series }: SignalChartProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const timeValueRef = useRef<HTMLOutputElement>(null);
  const amplitudeValueRef = useRef<HTMLOutputElement>(null);
  const displayUnit = series.unit === "grid_division" ? "grid" : series.unit;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return undefined;

    /** Reset both readouts when the pointer is outside the plotting area. */
    const resetReadouts = () => {
      if (timeValueRef.current) timeValueRef.current.value = "-- s";
      if (amplitudeValueRef.current) amplitudeValueRef.current.value = `-- ${displayUnit}`;
    };

    /** Report the nearest sampled time and amplitude under the chart cursor. */
    const updateReadouts = (plot: uPlot) => {
      const index = plot.cursor.idx;
      if (index === null || index === undefined || (plot.cursor.left ?? -1) < 0) {
        resetReadouts();
        return;
      }
      const time = plot.data[0][index];
      const amplitude = plot.data[1]?.[index];
      if (typeof time !== "number" || typeof amplitude !== "number") {
        resetReadouts();
        return;
      }
      if (timeValueRef.current) timeValueRef.current.value = `${time.toFixed(3)} s`;
      if (amplitudeValueRef.current) {
        amplitudeValueRef.current.value = `${amplitude.toFixed(4)} ${displayUnit}`;
      }
    };

    /** Create a chart sized to its research workspace container. */
    const buildChart = () => {
      host.replaceChildren();
      const width = Math.max(320, host.clientWidth);
      return new uPlot(
        {
          width,
          height: 220,
          cursor: { drag: { x: true, y: false } },
          hooks: { setCursor: [updateReadouts] },
          legend: { show: false },
          scales: { x: { time: false } },
          axes: [
            { label: "Time (s)", stroke: "#64748b", grid: { stroke: "#dbe4ef" } },
            { label: series.unit, stroke: "#64748b", grid: { stroke: "#e8eef6" }, size: 62 },
          ],
          series: [
            {},
            {
              label: series.name,
              stroke: TRACE_COLORS[series.index % TRACE_COLORS.length] ?? TRACE_COLORS[0],
              width: 1.25,
            },
          ],
        },
        [series.time_s, series.amplitude],
        host,
      );
    };

    let chart = buildChart();
    const observer = new ResizeObserver(() => {
      chart.setSize({ width: Math.max(320, host.clientWidth), height: 220 });
    });
    resetReadouts();
    host.addEventListener("mouseleave", resetReadouts);
    observer.observe(host);
    return () => {
      host.removeEventListener("mouseleave", resetReadouts);
      observer.disconnect();
      chart.destroy();
    };
  }, [displayUnit, series]);

  return (
    <article className="signal-card">
      <header>
        <strong>{series.name}</strong>
        <span>{series.original_samples.toLocaleString()} samples · {series.fs_hz} Hz</span>
      </header>
      <div className="signal-chart" ref={hostRef} />
      <div className="signal-readouts" aria-label="Waveform cursor values">
        <div>
          <span>Time</span>
          <output ref={timeValueRef}>-- s</output>
        </div>
        <div>
          <span>Amplitude</span>
          <output ref={amplitudeValueRef}>-- {displayUnit}</output>
        </div>
      </div>
    </article>
  );
}
