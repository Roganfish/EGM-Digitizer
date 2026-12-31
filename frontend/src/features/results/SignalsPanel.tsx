import { Download } from "lucide-react";
import { useEffect, useState } from "react";

import { downloadLead, getSignals } from "../../api/client";
import type { ActivePage, OutputFormat, SignalResponse } from "../../api/types";
import { SignalChart } from "./SignalChart";

interface SignalsPanelProps {
  jobId: string;
  activePage: ActivePage;
  samplingRate: number;
  sweepSpeed: number;
  formats: OutputFormat[];
  notify: (message: string) => void;
  notifySuccess: (message: string) => void;
}

/** Coordinate lead selection, signal loading, calibration details, and lead export. */
export function SignalsPanel({
  jobId,
  activePage,
  samplingRate,
  sweepSpeed,
  formats,
  notify,
  notifySuccess,
}: SignalsPanelProps) {
  const [selectedLead, setSelectedLead] = useState<number | null>(null);
  const [signals, setSignals] = useState<SignalResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    getSignals(jobId, activePage.document.index, activePage.page.index, selectedLead, sweepSpeed)
      .then((response) => active && setSignals(response))
      .catch((error: Error) => active && notify(error.message))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [activePage, jobId, notify, selectedLead, sweepSpeed]);

  useEffect(() => setSelectedLead(null), [activePage]);

  const lead = selectedLead === null ? null : activePage.page.leads[selectedLead] ?? null;

  /** Validate output settings and request a single-lead research export. */
  const exportSelectedLead = async () => {
    if (!lead) return;
    if (formats.length === 0) {
      notify("Select at least one output format before downloading.");
      return;
    }
    try {
      const savedName = await downloadLead(
        jobId,
        activePage,
        lead,
        samplingRate,
        sweepSpeed,
        formats,
      );
      if (savedName) notifySuccess(`Saved ${savedName}`);
    } catch (error) {
      notify(error instanceof Error ? error.message : "Lead export failed.");
    }
  };

  return (
    <div className="panel-stack">
      <div className="lead-selector" role="group" aria-label="Displayed signal">
        <button
          type="button"
          className={selectedLead === null ? "is-active" : ""}
          onClick={() => setSelectedLead(null)}
        >
          All leads
        </button>
        {activePage.page.leads.map((item) => (
          <button
            type="button"
            className={selectedLead === item.index ? "is-active" : ""}
            key={item.index}
            onClick={() => setSelectedLead(item.index)}
          >
            Lead {item.index + 1} · {item.name}
          </button>
        ))}
      </div>

      {loading && <div className="loading-panel">Loading waveform data…</div>}
      {!loading && signals?.series.map((item) => <SignalChart key={item.index} series={item} />)}

      {lead && (
        <section className="lead-information">
          <div className="section-heading-row">
            <div>
              <span className="eyebrow">Selected lead</span>
              <h3>Lead information</h3>
            </div>
            <button className="secondary-button" type="button" onClick={exportSelectedLead}>
              <Download size={16} /> Download lead
            </button>
          </div>
          {!activePage.page.has_reference ? (
            <p className="reference-prompt">Please upload a reference for lead information.</p>
          ) : (
            <div className="measurement-grid">
              <div><span>Configuration</span><strong>{lead.name}</strong></div>
              <div><span>Calibration label</span><strong>{lead.calibration_mv === null ? "Not detected" : `${lead.calibration_mv.toPrecision(4)} mV`}</strong></div>
              <div><span>Pulse height</span><strong>{lead.pulse_height_px === null ? "Not detected" : `${lead.pulse_height_px.toFixed(1)} px`}</strong></div>
              <div><span>Amplitude scale</span><strong>{lead.mv_per_grid === null ? "Not available" : `${lead.mv_per_grid.toPrecision(5)} mV/grid`}</strong></div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
