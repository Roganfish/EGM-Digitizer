import { Download } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { downloadRecording } from "../../api/client";
import type { ActivePage, JobSummary, OutputFormat } from "../../api/types";
import { SignalsPanel } from "./SignalsPanel";
import { SourcePanel } from "./SourcePanel";

interface ResultsWorkspaceProps {
  job: JobSummary;
  samplingRate: number;
  sweepSpeed: number;
  formats: OutputFormat[];
  notify: (message: string) => void;
  notifySuccess: (message: string) => void;
}

type ResultTab = "overview" | "signals" | "source";

interface StoredResultView {
  activeKey: string;
  tab: ResultTab;
}

/** Restore a validated page and tab selection for one completed job. */
function loadResultView(jobId: string): StoredResultView {
  const fallback: StoredResultView = { activeKey: "0:0", tab: "overview" };
  try {
    const value = window.sessionStorage.getItem(`egm-result-view:${jobId}`);
    if (!value) return fallback;
    const stored = JSON.parse(value) as Partial<StoredResultView>;
    const validTab = stored.tab === "overview" || stored.tab === "signals" || stored.tab === "source";
    return {
      activeKey: typeof stored.activeKey === "string" ? stored.activeKey : fallback.activeKey,
      tab: validTab ? stored.tab as ResultTab : fallback.tab,
    };
  } catch {
    return fallback;
  }
}

/** Render completed batch summaries and page-level scientific inspection tools. */
export function ResultsWorkspace({ job, samplingRate, sweepSpeed, formats, notify, notifySuccess }: ResultsWorkspaceProps) {
  const initialView = useMemo(() => loadResultView(job.id), [job.id]);
  const pages = useMemo<ActivePage[]>(
    () => job.documents.flatMap((document) => document.pages.map((page) => ({ document, page }))),
    [job.documents],
  );
  const [activeKey, setActiveKey] = useState(initialView.activeKey);
  const [tab, setTab] = useState<ResultTab>(initialView.tab);
  const activePage =
    pages.find(({ document, page }) => `${document.index}:${page.index}` === activeKey) ?? pages[0];

  useEffect(() => {
    if (!activePage) return;
    const effectiveKey = `${activePage.document.index}:${activePage.page.index}`;
    window.sessionStorage.setItem(
      `egm-result-view:${job.id}`,
      JSON.stringify({ activeKey: effectiveKey, tab }),
    );
  }, [activePage, job.id, tab]);

  if (!activePage) return <div className="empty-panel">No digitized page is available.</div>;

  const leadCount = pages.reduce((total, item) => total + item.page.leads.length, 0);
  const calibratedCount = pages.filter((item) => item.page.amplitude_calibrated).length;
  const pageCount = new Set(pages.map(({ document, page }) => `${document.index}:${page.page_number}`)).size;

  /** Validate output settings and export every lead from the active recording page. */
  const exportActiveRecording = async () => {
    if (formats.length === 0) {
      notify("Select at least one output format before downloading.");
      return;
    }
    try {
      const savedName = await downloadRecording(
        job.id,
        activePage.document.index,
        activePage.page.index,
        activePage.document.source_name,
        activePage.page.page_number,
        activePage.document.pages.length,
        samplingRate,
        sweepSpeed,
        formats,
        activePage.page.part_number,
      );
      if (savedName) notifySuccess(`Saved ${savedName}`);
    } catch (error) {
      notify(error instanceof Error ? error.message : "Recording export failed.");
    }
  };
  const secondsPerGrid = 1 / sweepSpeed;
  const durationScale = secondsPerGrid / 0.04;

  return (
    <div className="results-workspace">
      <section className="metric-grid" aria-label="Batch summary">
        <div><span>Recordings</span><strong>{job.documents.length}</strong></div>
        <div><span>EGM pages</span><strong>{pageCount}</strong></div>
        <div><span>Detected leads</span><strong>{leadCount}</strong></div>
        <div><span>mV calibrated</span><strong>{calibratedCount}/{pages.length}</strong></div>
      </section>

      <section className="workspace-card">
        <div className="recording-header">
          <div>
            <span className="eyebrow">Active recording</span>
            <h2>{activePage.document.source_name}</h2>
          </div>
          <div className="recording-actions">
            {pages.length > 1 && (
              <label className="compact-select">
                <span>Recording page</span>
                <select value={`${activePage.document.index}:${activePage.page.index}`} onChange={(event) => setActiveKey(event.target.value)}>
                  {pages.map(({ document, page }) => (
                    <option value={`${document.index}:${page.index}`} key={`${document.index}:${page.index}`}>
                      {document.source_name}{document.pages.length > 1 ? ` · page ${page.page_number}` : ""}
                      {page.part_number != null ? ` · part ${page.part_number}/${page.part_count}` : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="secondary-button recording-download" type="button" onClick={exportActiveRecording}>
              <Download size={16} /> Download recording
            </button>
          </div>
        </div>

        <nav className="result-tabs" aria-label="Result sections">
          <button className={tab === "overview" ? "is-active" : ""} onClick={() => setTab("overview")} type="button">Overview</button>
          <button className={tab === "signals" ? "is-active" : ""} onClick={() => setTab("signals")} type="button">Signals</button>
          <button className={tab === "source" ? "is-active" : ""} onClick={() => setTab("source")} type="button">Source trace</button>
        </nav>

        <div className="result-tab-content">
          {tab === "overview" && (
            <div className="panel-stack">
              <div className="result-status">
                <div>
                  <strong>{activePage.page.leads.length} leads reconstructed</strong>
                  <span>Time uses {secondsPerGrid.toFixed(3)} s/small grid ({sweepSpeed} mm/s). Export rate: {samplingRate} Hz.</span>
                </div>
                <span className={`status-chip${activePage.page.amplitude_calibrated ? " calibrated" : ""}`}>
                  {activePage.page.amplitude_calibrated ? "Calibrated to mV" : "Grid-relative amplitude"}
                </span>
              </div>
              {activePage.page.warning && <div className="warning-banner">{activePage.page.warning}</div>}
              <div className="table-scroll">
                <table>
                  <thead><tr><th>Lead</th><th>Configuration</th><th>Export samples</th><th>Duration</th><th>Unit</th><th>Calibration</th></tr></thead>
                  <tbody>
                    {activePage.page.leads.map((lead) => (
                      <tr key={lead.index}>
                        <td>{lead.index + 1}</td>
                        <td>{lead.name}</td>
                        <td>{(Math.floor(lead.duration_s * durationScale * samplingRate) + 1).toLocaleString()}</td>
                        <td>{(lead.duration_s * durationScale).toFixed(3)} s</td>
                        <td>{activePage.page.amplitude_unit}</td>
                        <td>{lead.calibration_mv === null ? "—" : `${lead.calibration_mv} mV`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {tab === "signals" && (
            <SignalsPanel
              jobId={job.id}
              activePage={activePage}
              samplingRate={samplingRate}
              sweepSpeed={sweepSpeed}
              formats={formats}
              notify={notify}
              notifySuccess={notifySuccess}
            />
          )}
          {tab === "source" && <SourcePanel jobId={job.id} activePage={activePage} notify={notify} />}
        </div>
      </section>
    </div>
  );
}
