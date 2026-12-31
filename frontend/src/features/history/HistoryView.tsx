import { Trash2 } from "lucide-react";

import type { JobSummary } from "../../api/types";

interface HistoryViewProps {
  jobs: JobSummary[];
  loading: boolean;
  onOpen: (job: JobSummary) => void;
  onDelete: (job: JobSummary) => void;
}

/** Present session-local processing history without persisting clinical files. */
export function HistoryView({ jobs, loading, onOpen, onDelete }: HistoryViewProps) {
  if (loading) return <div className="loading-panel main-loading">Loading session history…</div>;
  return (
    <section className="history-card">
      <div className="section-heading-row">
        <div>
          <span className="eyebrow">Current browser session</span>
          <h2>Processing history</h2>
        </div>
      </div>
      {jobs.length === 0 ? (
        <div className="empty-panel">No recordings have been processed in this session.</div>
      ) : (
        <div className="table-scroll">
          <table>
            <thead><tr><th>Created</th><th>Status</th><th>Recordings</th><th>References</th><th>Result</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
            <tbody>
              {jobs.map((job) => {
                const running = job.status === "queued" || job.status === "processing";
                return (
                  <tr
                    className={job.documents.length ? "clickable-row" : ""}
                    key={job.id}
                    onClick={() => job.documents.length && onOpen(job)}
                  >
                    <td>{new Date(job.created_at).toLocaleString()}</td>
                    <td><span className={`history-status ${job.status}`}>{job.stage}</span></td>
                    <td>{job.recording_count}</td>
                    <td>{job.reference_count}</td>
                    <td>{job.documents.length ? `${job.documents.length} recording(s)` : "—"}</td>
                    <td className="history-action-cell">
                      <button
                        className="history-delete-button"
                        type="button"
                        aria-label="Delete history item"
                        disabled={running}
                        title={running ? "A running job cannot be deleted" : "Delete history item"}
                        onClick={(event) => {
                          event.stopPropagation();
                          onDelete(job);
                        }}
                      >
                        <Trash2 size={15} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
