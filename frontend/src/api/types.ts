export type JobStatus =
  | "queued"
  | "processing"
  | "completed"
  | "completed_with_errors"
  | "failed";

export interface LeadSummary {
  index: number;
  name: string;
  samples: number;
  duration_s: number;
  calibration_mv: number | null;
  pulse_height_px: number | null;
  mv_per_grid: number | null;
}

export interface PageSummary {
  index: number;
  page_number: number;
  part_number?: number | null;
  part_count?: number;
  layout_id: string;
  amplitude_unit: string;
  amplitude_calibrated: boolean;
  has_reference: boolean;
  source_width_px: number;
  source_height_px: number;
  grid_spacing_x_px: number;
  grid_spacing_y_px: number;
  output_fs_hz: number;
  warning: string | null;
  leads: LeadSummary[];
}

export interface DocumentSummary {
  index: number;
  source_name: string;
  processed_at: string;
  ignored_pages: string[];
  pages: PageSummary[];
}

export interface JobSummary {
  id: string;
  status: JobStatus;
  progress: number;
  stage: string;
  created_at: string;
  updated_at: string;
  recording_count: number;
  reference_count: number;
  documents: DocumentSummary[];
  errors: string[];
}

export interface JobListResponse {
  jobs: JobSummary[];
}

export interface SignalSeries {
  index: number;
  name: string;
  unit: string;
  fs_hz: number;
  original_samples: number;
  displayed_samples: number;
  time_s: number[];
  amplitude: number[];
}

export interface SignalResponse {
  source_name: string;
  page_number: number;
  seconds_per_grid: number;
  series: SignalSeries[];
}

export type OutputFormat = "csv" | "mat" | "wfdb";
export type ThemeMode = "system" | "light" | "dark";

export interface ActivePage {
  document: DocumentSummary;
  page: PageSummary;
}
