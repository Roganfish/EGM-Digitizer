import { useEffect, useState } from "react";

import { getSourceOverlay } from "../../api/client";
import type { ActivePage } from "../../api/types";

const TRACE_COLORS = ["#0891b2", "#4f46e5", "#0f9f6e", "#d97706"];

interface SourcePanelProps {
  jobId: string;
  activePage: ActivePage;
  notify: (message: string) => void;
}

/** Load the authenticated source overlay without exposing session IDs in URLs. */
export function SourcePanel({ jobId, activePage, notify }: SourcePanelProps) {
  const [sourceUrl, setSourceUrl] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let currentUrl: string | null = null;
    setSourceUrl(null);
    getSourceOverlay(jobId, activePage.document.index, activePage.page.index)
      .then((url) => {
        // A slow answer for a page the user has left must not replace the current one.
        if (!active) {
          URL.revokeObjectURL(url);
          return;
        }
        currentUrl = url;
        setSourceUrl(url);
      })
      .catch((error: Error) => {
        if (active) notify(error.message);
      });
    return () => {
      active = false;
      if (currentUrl) URL.revokeObjectURL(currentUrl);
    };
  }, [activePage, jobId, notify]);

  if (!sourceUrl) return <div className="loading-panel">Preparing source trace…</div>;
  const page = activePage.page;
  const amplitudeUnit = page.amplitude_unit === "grid_division" ? "small grid" : page.amplitude_unit;
  return (
    <div className="source-trace-panel">
      <div className="source-summary" aria-label="Source detection summary">
        <span><strong>{page.leads.length}</strong> leads</span>
        <span><strong>{page.grid_spacing_x_px.toFixed(1)} × {page.grid_spacing_y_px.toFixed(1)} px</strong> small grid</span>
        <span><strong>{amplitudeUnit}</strong> amplitude</span>
      </div>
      <figure className="source-figure">
        <img src={sourceUrl} alt={`Detected ROI and extracted centerlines for ${activePage.document.source_name}`} />
        <figcaption>
          <span className="source-legend-item"><i className="roi-swatch" />Detected waveform ROI</span>
          {page.leads.map((lead, position) => (
            <span className="source-legend-item" key={lead.index} title={lead.name}>
              <i style={{ backgroundColor: TRACE_COLORS[position % TRACE_COLORS.length] }} />
              L{position + 1} · {lead.name}
            </span>
          ))}
        </figcaption>
      </figure>
    </div>
  );
}
