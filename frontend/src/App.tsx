import {
  Activity,
  Check,
  Download,
  EllipsisVertical,
  FlaskConical,
  History,
  House,
  Layers3,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  ScanLine,
  Sun,
  UploadCloud,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, createJob, deleteJob, downloadBatch, getJob, getSessionId, listJobs } from "./api/client";
import type { JobSummary, OutputFormat, ThemeMode } from "./api/types";
import { loadPendingUploads, savePendingUploads } from "./lib/uploadStore";
import { HistoryView } from "./features/history/HistoryView";
import { ResultsWorkspace } from "./features/results/ResultsWorkspace";
import { UploadField } from "./features/upload/UploadField";

const TERMINAL_STATUSES = new Set(["completed", "completed_with_errors", "failed"]);
const OUTPUT_FORMATS: OutputFormat[] = ["csv", "mat", "wfdb"];
const ACTIVE_JOB_KEY = "egm-active-job";
const SIDEBAR_COLLAPSED_KEY = "egm-sidebar-collapsed";
const ACTIVE_VIEW_KEY = "egm-active-view";
const JOB_POLL_INTERVAL_MS = 300;
const JOB_POLL_RETRY_MS = 3000;
type AppView = "home" | "workspace" | "history";

/** Restore only a recognized top-level view and otherwise use the workspace. */
function loadActiveView(): AppView {
  const storedView = window.sessionStorage.getItem(ACTIVE_VIEW_KEY);
  return storedView === "home" || storedView === "history" || storedView === "workspace"
    ? storedView
    : "workspace";
}

/** Resolve the effective document theme and keep it synchronized with the OS. */
function useTheme(mode: ThemeMode) {
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const effective = mode === "system" ? (media.matches ? "dark" : "light") : mode;
      document.documentElement.dataset.theme = effective;
    };
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [mode]);
}

/** Render the research workspace and coordinate browser state with the FastAPI job API. */
export default function App() {
  const [recordings, setRecordings] = useState<File[]>([]);
  const [references, setReferences] = useState<File[]>([]);
  const [samplingRateOption, setSamplingRateOption] = useState("500");
  const [customSamplingRate, setCustomSamplingRate] = useState(500);
  const [sweepSpeedOption, setSweepSpeedOption] = useState("25");
  const [customSweepSpeed, setCustomSweepSpeed] = useState(25);
  const [formats, setFormats] = useState<OutputFormat[]>(OUTPUT_FORMATS);
  const [job, setJob] = useState<JobSummary | null>(null);
  const [history, setHistory] = useState<JobSummary[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [view, setView] = useState<AppView>(loadActiveView);
  const [theme, setTheme] = useState<ThemeMode>("system");
  const [themeMenuOpen, setThemeMenuOpen] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [successNotice, setSuccessNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [restoringSession, setRestoringSession] = useState(true);
  const [pendingDelete, setPendingDelete] = useState<JobSummary | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(
    () => window.sessionStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "true",
  );
  const themeMenuRef = useRef<HTMLDivElement>(null);
  const notifiedJobRef = useRef<string | null>(null);
  const [pollFailures, setPollFailures] = useState(0);
  const samplingRate = samplingRateOption === "custom" ? customSamplingRate : Number(samplingRateOption);
  const sweepSpeed = sweepSpeedOption === "custom" ? customSweepSpeed : Number(sweepSpeedOption);
  useTheme(theme);

  const notify = useCallback((message: string) => {
    setSuccessNotice(null);
    setNotice(message);
  }, []);
  const notifySuccess = useCallback((message: string) => setSuccessNotice(message), []);

  useEffect(() => {
    if (!successNotice) return undefined;
    const timer = window.setTimeout(() => setSuccessNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [successNotice]);

  useEffect(() => {
    window.sessionStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(sidebarCollapsed));
  }, [sidebarCollapsed]);

  useEffect(() => {
    window.sessionStorage.setItem(ACTIVE_VIEW_KEY, view);
  }, [view]);

  useEffect(() => {
    let active = true;

    /** Restore pending files and the last active server job after a page refresh. */
    const restoreSession = async () => {
      try {
        const pending = await loadPendingUploads(getSessionId());
        if (active) {
          setRecordings(pending.recordings);
          setReferences(pending.references.slice(0, 1));
        }
      } catch {
        if (active) notify("Pending uploads could not be restored from this browser.");
      }

      const previousJobId = window.sessionStorage.getItem(ACTIVE_JOB_KEY);
      if (previousJobId) {
        try {
          const previousJob = await getJob(previousJobId);
          if (active) setJob(previousJob);
        } catch {
          window.sessionStorage.removeItem(ACTIVE_JOB_KEY);
          if (active) notify("The previous processing job is no longer available on this server.");
        }
      }
      if (active) setRestoringSession(false);
    };

    void restoreSession();
    return () => {
      active = false;
    };
  }, [notify]);

  useEffect(() => {
    if (restoringSession) return;
    savePendingUploads(getSessionId(), recordings, references).catch(() => {
      notify("Pending uploads could not be preserved for page refresh.");
    });
  }, [notify, recordings, references, restoringSession]);

  useEffect(() => {
    if (restoringSession) return;
    if (job) window.sessionStorage.setItem(ACTIVE_JOB_KEY, job.id);
    else window.sessionStorage.removeItem(ACTIVE_JOB_KEY);
  }, [job, restoringSession]);

  useEffect(() => {
    if (!job || TERMINAL_STATUSES.has(job.status)) return undefined;
    const timer = window.setTimeout(() => {
      getJob(job.id)
        .then((latest) => {
          setPollFailures(0);
          setJob(latest);
        })
        .catch((error: Error) => {
          if (error instanceof ApiError && error.status === 404) {
            notify(error.message);
            setJob(null);
            return;
          }
          // A network blip or a rate limit passes: keep asking, and speak up if it persists.
          if (pollFailures === 4) notify(`Still trying to reach the server: ${error.message}`);
          setPollFailures((count) => count + 1);
        });
    }, pollFailures ? JOB_POLL_RETRY_MS : JOB_POLL_INTERVAL_MS);
    return () => window.clearTimeout(timer);
  }, [job, notify, pollFailures]);

  useEffect(() => {
    if (!job || job.errors.length === 0 || !TERMINAL_STATUSES.has(job.status)) return;
    if (notifiedJobRef.current === job.id) return;
    notifiedJobRef.current = job.id;
    notify(job.errors.join("\n"));
  }, [job, notify]);

  useEffect(() => {
    /** Close the appearance menu when the user clicks elsewhere. */
    const closeMenu = (event: MouseEvent) => {
      if (!themeMenuRef.current?.contains(event.target as Node)) setThemeMenuOpen(false);
    };
    document.addEventListener("mousedown", closeMenu);
    return () => document.removeEventListener("mousedown", closeMenu);
  }, []);

  useEffect(() => {
    if (view !== "history") return;
    setHistoryLoading(true);
    listJobs()
      .then((response) => setHistory(response.jobs))
      .catch((error: Error) => notify(error.message))
      .finally(() => setHistoryLoading(false));
  }, [notify, view]);

  /** Start processing only after validating the single shared-reference policy. */
  const processRecordings = async () => {
    if (recordings.length === 0) {
      notify("Select at least one EGM PNG or PDF before processing.");
      return;
    }
    if (references.length > 1) {
      notify("Select only one shared reference per batch.");
      return;
    }
    const files = [...recordings, ...references];
    if (files.length > 64 || files.reduce((total, file) => total + file.size, 0) > 250 * 1024 * 1024) {
      notify("A processing batch is limited to 64 files and 250 MB in total.");
      return;
    }
    setSubmitting(true);
    try {
      setJob(await createJob(recordings, references));
      setView("workspace");
    } catch (error) {
      notify(error instanceof Error ? error.message : "Processing could not be started.");
    } finally {
      setSubmitting(false);
    }
  };

  /** Validate the selected formats before downloading a completed batch. */
  const exportBatch = async () => {
    if (!job || !TERMINAL_STATUSES.has(job.status) || job.documents.length === 0) {
      notify("Process at least one EGM recording before downloading.");
      return;
    }
    if (formats.length === 0) {
      notify("Select at least one output format before downloading.");
      return;
    }
    try {
      const resultCount = job.documents.reduce((total, document) => total + document.pages.length, 0);
      const savedName = await downloadBatch(job.id, samplingRate, sweepSpeed, formats, resultCount);
      if (savedName) notifySuccess(`Saved ${savedName}`);
    } catch (error) {
      notify(error instanceof Error ? error.message : "Batch export failed.");
    }
  };

  /** Toggle one output format without changing the user's other selections. */
  const toggleFormat = (format: OutputFormat) => {
    setFormats((current) =>
      current.includes(format) ? current.filter((item) => item !== format) : [...current, format],
    );
  };

  /** Delete a confirmed finished job and clear it from every visible client state. */
  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await deleteJob(pendingDelete.id);
      setHistory((current) => current.filter((item) => item.id !== pendingDelete.id));
      if (job?.id === pendingDelete.id) setJob(null);
      setPendingDelete(null);
    } catch (error) {
      setPendingDelete(null);
      notify(error instanceof Error ? error.message : "History item could not be deleted.");
    } finally {
      setDeleting(false);
    }
  };

  const isProcessing = job?.status === "queued" || job?.status === "processing";
  const isComplete = job && TERMINAL_STATUSES.has(job.status) && job.documents.length > 0;

  return (
    <div className={`app-shell${sidebarCollapsed ? " sidebar-collapsed" : ""}`}>
      <aside className="sidebar">
        <button
          className="sidebar-toggle"
          type="button"
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          onClick={() => setSidebarCollapsed((collapsed) => !collapsed)}
        >
          {sidebarCollapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
        </button>
        <header className="brand">
          <span className="brand-mark"><Activity size={19} /></span>
          <span><strong>EGM Laboratory</strong><small>Signal digitization workspace</small></span>
        </header>

        <div className="sidebar-section-label">01 · Input batch</div>
        <UploadField label="EGM recordings" files={recordings} onChange={setRecordings} onError={notify} />
        <UploadField
          label="Shared reference · optional"
          files={references}
          onChange={setReferences}
          onError={notify}
          allowMultiple={false}
        />
        <div className="upload-summary">
          <span>{recordings.length} EGM file(s) · {references.length} reference file(s)</span>
          {(recordings.length > 0 || references.length > 0) && (
            <button type="button" onClick={() => { setRecordings([]); setReferences([]); }}>Clear all</button>
          )}
        </div>
        <button
          className="primary-button process-button"
          type="button"
          disabled={restoringSession || submitting || isProcessing}
          onClick={processRecordings}
        >
          <ScanLine size={17} />
          {restoringSession ? "Restoring…" : submitting ? "Uploading…" : isProcessing ? "Processing…" : "Process recordings"}
        </button>

        <div className="sidebar-divider" />
        <div className="sidebar-section-label">02 · Output settings</div>
        <label className="setting-field">
          <span>Sweep speed</span>
          <select value={sweepSpeedOption} onChange={(event) => setSweepSpeedOption(event.target.value)}>
            <option value="10">10 mm/s</option>
            <option value="25">25 mm/s</option>
            <option value="50">50 mm/s</option>
            <option value="100">100 mm/s</option>
            <option value="custom">Custom</option>
          </select>
          {sweepSpeedOption === "custom" && (
            <input
              aria-label="Custom sweep speed"
              type="number"
              min={1}
              max={1000}
              step={0.1}
              value={customSweepSpeed}
              onChange={(event) => {
                const value = event.currentTarget.valueAsNumber;
                if (Number.isFinite(value)) setCustomSweepSpeed(Math.min(1000, Math.max(1, value)));
              }}
            />
          )}
          <small className="setting-hint">{(1 / sweepSpeed).toFixed(3)} s per small grid</small>
        </label>
        <label className="setting-field">
          <span>Sampling rate</span>
          <select value={samplingRateOption} onChange={(event) => setSamplingRateOption(event.target.value)}>
            <option value="250">250 Hz</option>
            <option value="500">500 Hz</option>
            <option value="1000">1000 Hz</option>
            <option value="2000">2000 Hz</option>
            <option value="custom">Custom</option>
          </select>
          {samplingRateOption === "custom" && (
            <input
              aria-label="Custom sampling rate"
              type="number"
              min={1}
              max={20000}
              step={1}
              value={customSamplingRate}
              onChange={(event) => {
                const value = event.currentTarget.valueAsNumber;
                if (Number.isFinite(value)) setCustomSamplingRate(Math.min(20000, Math.max(1, Math.round(value))));
              }}
            />
          )}
        </label>
        <fieldset className="format-field">
          <legend>File formats</legend>
          <div className="format-options">
            {OUTPUT_FORMATS.map((format) => (
              <button
                className={formats.includes(format) ? "is-selected" : ""}
                type="button"
                key={format}
                onClick={() => toggleFormat(format)}
              >
                {formats.includes(format) && <Check size={13} />}{format.toUpperCase()}
              </button>
            ))}
          </div>
        </fieldset>
        <button className="download-button" type="button" onClick={exportBatch}>
          <Download size={16} /> Download batch
        </button>
        <p className="privacy-note">Pending files stay in this browser for refresh recovery. Submitted results are held on the server for a limited time, then deleted.</p>
      </aside>

      <main className="main-content">
        <header className="topbar">
          <div>
            <span className="eyebrow">Electrophysiology · Research tools</span>
            <h1>Intracardiac EGM Digitizer</h1>
            <p>Reconstruct, calibrate, inspect, and export waveform data from clinical reports.</p>
          </div>
          <div className="topbar-actions">
            <nav className="view-switch" aria-label="Workspace navigation">
              <button className={view === "home" ? "is-active" : ""} type="button" onClick={() => setView("home")}><House size={15} /> Home</button>
              <button className={view === "workspace" ? "is-active" : ""} type="button" onClick={() => setView("workspace")}>Workspace</button>
              <button className={view === "history" ? "is-active" : ""} type="button" onClick={() => setView("history")}><History size={15} /> History</button>
            </nav>
            <div className="theme-menu" ref={themeMenuRef}>
              <button className="icon-button" type="button" aria-label="Appearance" onClick={() => setThemeMenuOpen((open) => !open)}>
                <EllipsisVertical size={20} />
              </button>
              {themeMenuOpen && (
                <div className="theme-popover">
                  <strong>Appearance</strong>
                  {(["system", "light", "dark"] as ThemeMode[]).map((mode) => (
                    <button type="button" className={theme === mode ? "is-active" : ""} key={mode} onClick={() => { setTheme(mode); setThemeMenuOpen(false); }}>
                      {mode === "system" ? <Layers3 size={15} /> : mode === "light" ? <Sun size={15} /> : <Moon size={15} />}
                      {mode[0]?.toUpperCase()}{mode.slice(1)}
                      {theme === mode && <Check size={14} />}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </header>

        {restoringSession ? (
          <div className="loading-panel main-loading">Restoring browser session…</div>
        ) : view === "history" ? (
          <HistoryView
            jobs={history}
            loading={historyLoading}
            onOpen={(selected) => { setJob(selected); setView("workspace"); }}
            onDelete={setPendingDelete}
          />
        ) : view === "workspace" && isProcessing && job ? (
          <section className="processing-card">
            <span className="processing-icon"><Activity size={24} /></span>
            <div>
              <span className="eyebrow">Deterministic processing</span>
              <h2>{job.stage}</h2>
              <p>OCR, grid calibration, and waveform extraction run only after submission.</p>
              <div className="progress-track"><span style={{ width: `${job.progress * 100}%` }} /></div>
              <small>{Math.round(job.progress * 100)}%</small>
            </div>
          </section>
        ) : view === "workspace" && isComplete && job ? (
          <ResultsWorkspace key={job.id} job={job} samplingRate={samplingRate} sweepSpeed={sweepSpeed} formats={formats} notify={notify} notifySuccess={notifySuccess} />
        ) : view === "workspace" && job?.status === "failed" ? (
          <section className="failure-card">
            <span className="eyebrow">Processing stopped</span>
            <h2>No usable EGM result was produced</h2>
            {job.errors.map((error) => <p key={error}>{error}</p>)}
          </section>
        ) : (
          <section className="landing-card">
            <div className="landing-copy">
              <span className="eyebrow">Ready for acquisition</span>
              <h2>Turn EGM reports into analysis-ready signals</h2>
              <p>Select PNG or PDF recordings, optionally add their reference, then start processing when the batch is ready.</p>
            </div>
            <div className="workflow-grid">
              <article><span><UploadCloud size={18} /></span><strong>Load a batch</strong><p>Multiple recordings with one optional shared reference.</p></article>
              <article><span><FlaskConical size={18} /></span><strong>Process explicitly</strong><p>OCR, layout detection, grid measurement, and trace reconstruction.</p></article>
              <article><span><Activity size={18} /></span><strong>Inspect and export</strong><p>Canvas signal review plus CSV, MAT, and WFDB outputs.</p></article>
            </div>
          </section>
        )}
      </main>

      {successNotice && (
        <div className="success-toast" role="status" aria-live="polite">
          <span className="success-toast-icon"><Check aria-hidden="true" size={17} /></span>
          <div><strong>Export saved</strong><p>{successNotice}</p></div>
          <button type="button" aria-label="Dismiss export notification" onClick={() => setSuccessNotice(null)}>×</button>
        </div>
      )}

      {notice && (
        <div className="modal-backdrop" role="presentation" onMouseDown={() => setNotice(null)}>
          <div className="notice-dialog" role="alertdialog" aria-modal="true" onMouseDown={(event) => event.stopPropagation()}>
            <span className="notice-icon">!</span>
            <div><strong>Action required</strong><p>{notice}</p></div>
            <button className="secondary-button" type="button" onClick={() => setNotice(null)}>Close</button>
          </div>
        </div>
      )}
      {pendingDelete && (
        <div className="modal-backdrop" role="presentation" onMouseDown={() => !deleting && setPendingDelete(null)}>
          <div className="notice-dialog" role="alertdialog" aria-modal="true" aria-labelledby="delete-dialog-title" onMouseDown={(event) => event.stopPropagation()}>
            <span className="notice-icon">!</span>
            <div>
              <strong id="delete-dialog-title">Delete processing history?</strong>
              <p>This permanently removes the uploaded source data and reconstructed signals for this job from the current server session. This action cannot be undone.</p>
            </div>
            <div className="dialog-actions">
              <button className="secondary-button" type="button" disabled={deleting} onClick={() => setPendingDelete(null)}>Cancel</button>
              <button className="danger-button" type="button" disabled={deleting} onClick={confirmDelete}>{deleting ? "Deleting…" : "Delete"}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
