import type { ActivePage, JobListResponse, JobSummary, LeadSummary, OutputFormat, SignalResponse } from "./types";

const API_ROOT = "/api/v1";
const SESSION_KEY = "egm-research-session";

interface BrowserWritableStream {
  write: (data: Blob) => Promise<void>;
  close: () => Promise<void>;
}

interface BrowserFileHandle {
  name: string;
  createWritable: () => Promise<BrowserWritableStream>;
}

type SavePickerWindow = Window & {
  showSaveFilePicker?: (options: { suggestedName: string }) => Promise<BrowserFileHandle>;
};

/** Return a stable anonymous identifier used only to isolate in-memory jobs. */
export function getSessionId(): string {
  const existing = window.sessionStorage.getItem(SESSION_KEY);
  if (existing) return existing;
  const created = window.crypto.randomUUID();
  window.sessionStorage.setItem(SESSION_KEY, created);
  return created;
}

/** Extract the public message from a versioned API error response. */
async function errorMessage(response: Response): Promise<string> {
  const fallback = `${response.status} ${response.statusText}`;
  const payload = (await response.json().catch(() => null)) as
    | { detail?: { message?: string } | string }
    | null;
  if (typeof payload?.detail === "string") return payload.detail;
  return payload?.detail?.message ?? fallback;
}

/** A failed API request, keeping its HTTP status. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/** Send one authenticated session request and decode its JSON body. */
async function requestJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-Session-ID", getSessionId());
  const response = await fetch(url, { ...init, headers });
  if (!response.ok) throw new ApiError(await errorMessage(response), response.status);
  return (await response.json()) as T;
}

/** Submit an explicit batch without changing the browser-owned upload list. */
export async function createJob(recordings: File[], references: File[]): Promise<JobSummary> {
  const form = new FormData();
  recordings.forEach((file) => form.append("recordings", file, file.name));
  references.forEach((file) => form.append("references", file, file.name));
  return requestJson<JobSummary>(`${API_ROOT}/jobs`, { method: "POST", body: form });
}

/** Fetch one processing snapshot for polling or result restoration. */
export function getJob(jobId: string): Promise<JobSummary> {
  return requestJson<JobSummary>(`${API_ROOT}/jobs/${jobId}`);
}

/** Fetch newest-first job history for the current browser tab. */
export function listJobs(): Promise<JobListResponse> {
  return requestJson<JobListResponse>(`${API_ROOT}/jobs`);
}

/** Fetch display-optimized signal arrays for all leads or one lead. */
export function getSignals(
  jobId: string,
  documentIndex: number,
  pageIndex: number,
  leadIndex: number | null,
  sweepSpeed: number,
): Promise<SignalResponse> {
  const query = new URLSearchParams({
    max_points: "6000",
    sweep: String(sweepSpeed),
  });
  if (leadIndex !== null) query.set("lead", String(leadIndex));
  return requestJson<SignalResponse>(
    `${API_ROOT}/jobs/${jobId}/documents/${documentIndex}/pages/${pageIndex}/signals?${query}`,
  );
}

/** Fetch an authenticated source-overlay image as a temporary object URL. */
export async function getSourceOverlay(
  jobId: string,
  documentIndex: number,
  pageIndex: number,
): Promise<string> {
  const response = await fetch(
    `${API_ROOT}/jobs/${jobId}/documents/${documentIndex}/pages/${pageIndex}/source-overlay.png`,
    { headers: { "X-Session-ID": getSessionId() } },
  );
  if (!response.ok) throw new Error(await errorMessage(response));
  return URL.createObjectURL(await response.blob());
}

/** Ask the browser for an explicit destination before any export is fetched. */
async function selectSaveHandle(suggestedName: string): Promise<BrowserFileHandle | null> {
  const pickerWindow = window as SavePickerWindow;
  if (!pickerWindow.showSaveFilePicker) {
    throw new Error(
      "This browser cannot ask for a save location. Use Chrome or Edge, or enable “Ask where to save each file” in your browser settings.",
    );
  }
  try {
    return await pickerWindow.showSaveFilePicker({ suggestedName });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") return null;
    throw error;
  }
}

/** Fetch one protected export and write it only to the destination chosen by the user. */
async function download(url: string, suggestedName: string): Promise<string | null> {
  const handle = await selectSaveHandle(suggestedName);
  if (!handle) return null;
  const response = await fetch(url, { headers: { "X-Session-ID": getSessionId() } });
  if (!response.ok) throw new Error(await errorMessage(response));
  const writable = await handle.createWritable();
  await writable.write(await response.blob());
  await writable.close();
  return handle.name || suggestedName;
}

/** Choose the direct-file suffix or ZIP suffix implied by the selected formats. */
function exportSuffix(formats: OutputFormat[], resultCount = 1): string {
  if (resultCount === 1 && formats.length === 1 && formats[0] === "csv") return ".csv";
  if (resultCount === 1 && formats.length === 1 && formats[0] === "mat") return ".mat";
  return ".zip";
}

/** Normalize a source filename to match the backend's safe export stem. */
function exportStem(sourceName: string, pageNumber: number, pageCount: number, partNumber?: number | null): string {
  const sourceStem = sourceName.replace(/\.[^.]+$/, "");
  const safeStem = sourceStem.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[._]+|[._]+$/g, "");
  const pageSuffix = pageCount > 1 ? `_page${String(pageNumber).padStart(3, "0")}` : "";
  const partSuffix = partNumber != null ? `_part${String(partNumber).padStart(2, "0")}` : "";
  return `${safeStem || "egm_recording"}${pageSuffix}${partSuffix}`;
}

function leadExportLabel(lead: LeadSummary): string {
  const configuration = lead.name.slice(lead.name.indexOf(":") + 1);
  const label = configuration.replace(/[^A-Za-z0-9]+/g, "");
  return label && !/^Lead\d+$/i.test(label) ? label : leadExportIndex(lead.index);
}

function leadExportIndex(index: number): string {
  return `lead${String(index + 1).padStart(2, "0")}`;
}

/** Download every successful page with the selected sampling rate and formats. */
export function downloadBatch(
  jobId: string,
  samplingRate: number,
  sweepSpeed: number,
  formats: OutputFormat[],
  resultCount: number,
): Promise<string | null> {
  const query = new URLSearchParams({
    fs: String(samplingRate),
    sweep: String(sweepSpeed),
    formats: formats.join(","),
  });
  return download(
    `${API_ROOT}/jobs/${jobId}/exports/batch?${query}`,
    `egm_batch_exports${exportSuffix(formats, resultCount)}`,
  );
}

/** Download every lead from the recording page currently open in the workspace. */
export function downloadRecording(
  jobId: string,
  documentIndex: number,
  pageIndex: number,
  sourceName: string,
  pageNumber: number,
  pageCount: number,
  samplingRate: number,
  sweepSpeed: number,
  formats: OutputFormat[],
  partNumber?: number | null,
): Promise<string | null> {
  const query = new URLSearchParams({
    fs: String(samplingRate),
    sweep: String(sweepSpeed),
    formats: formats.join(","),
  });
  const stem = exportStem(sourceName, pageNumber, pageCount, partNumber);
  return download(
    `${API_ROOT}/jobs/${jobId}/documents/${documentIndex}/pages/${pageIndex}/exports?${query}`,
    `${stem}${exportSuffix(formats)}`,
  );
}

/** Download one selected lead with the same export contract as the batch. */
export function downloadLead(
  jobId: string,
  { document, page }: ActivePage,
  lead: LeadSummary,
  samplingRate: number,
  sweepSpeed: number,
  formats: OutputFormat[],
): Promise<string | null> {
  const query = new URLSearchParams({
    lead: String(lead.index),
    fs: String(samplingRate),
    sweep: String(sweepSpeed),
    formats: formats.join(","),
  });
  const stem = exportStem(document.source_name, page.page_number, document.pages.length, page.part_number);
  const label = leadExportLabel(lead);
  const duplicate = page.leads.some((item) => item.index !== lead.index &&
    leadExportLabel(item).toLowerCase() === label.toLowerCase());
  const leadStem = duplicate ? `${label}.${leadExportIndex(lead.index)}` : label;
  return download(
    `${API_ROOT}/jobs/${jobId}/documents/${document.index}/pages/${page.index}/exports?${query}`,
    `${stem}.${leadStem}${exportSuffix(formats)}`,
  );
}

/** Delete one finished job and all of its in-memory source and result data. */
export async function deleteJob(jobId: string): Promise<void> {
  const headers = new Headers({ "X-Session-ID": getSessionId() });
  const response = await fetch(`${API_ROOT}/jobs/${jobId}`, { method: "DELETE", headers });
  if (!response.ok) throw new Error(await errorMessage(response));
}
