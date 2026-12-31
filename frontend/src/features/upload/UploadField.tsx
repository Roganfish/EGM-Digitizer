import { ChevronDown, ChevronUp, FileText, Upload, X } from "lucide-react";
import { useRef, useState } from "react";

import { formatFileSize, mergeUniqueFiles } from "../../lib/files";

interface UploadFieldProps {
  label: string;
  files: File[];
  onChange: (files: File[]) => void;
  onError: (message: string) => void;
  allowMultiple?: boolean;
}

const COLLAPSED_FILE_LIMIT = 3;
const INPUT_PICKER_ID = "egm-input-files";

interface ModernFilePickerOptions {
  id: string;
  multiple: boolean;
  excludeAcceptAllOption: boolean;
  types: Array<{
    description: string;
    accept: Record<string, string[]>;
  }>;
}

interface ModernPickerWindow extends Window {
  showOpenFilePicker?: (options: ModernFilePickerOptions) => Promise<FileSystemFileHandle[]>;
}

/** Render a stable drag-and-drop field whose files never depend on server rerenders. */
export function UploadField({
  label,
  files,
  onChange,
  onError,
  allowMultiple = true,
}: UploadFieldProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [expanded, setExpanded] = useState(false);

  /** Validate selected files, merging batches or replacing the single-file value. */
  const acceptFiles = (selected: FileList | File[]) => {
    const incoming = Array.from(selected);
    if (!allowMultiple && incoming.length > 1) {
      onError("Select only one shared reference per batch.");
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    const unsupported = incoming.find((file) => !/\.(png|pdf)$/i.test(file.name));
    const oversized = incoming.find((file) => file.size > 25 * 1024 * 1024);
    if (unsupported) onError(`${unsupported.name} is not a PNG or PDF file.`);
    if (oversized) onError(`${oversized.name} exceeds the 25 MB file limit.`);
    const accepted = incoming.filter(
      (file) => /\.(png|pdf)$/i.test(file.name) && file.size <= 25 * 1024 * 1024,
    );
    onChange(allowMultiple ? mergeUniqueFiles(files, accepted) : accepted.slice(0, 1));
    if (inputRef.current) inputRef.current.value = "";
  };

  /** Remove exactly one displayed file without changing the remaining order. */
  const removeFile = (position: number) => {
    onChange(files.filter((_file, index) => index !== position));
  };

  /** Open the directory-remembering picker when supported, with the file input as fallback. */
  const browseFiles = async () => {
    const picker = (window as ModernPickerWindow).showOpenFilePicker;
    if (!window.isSecureContext || picker === undefined) {
      inputRef.current?.click();
      return;
    }
    try {
      const handles = await picker({
        id: INPUT_PICKER_ID,
        multiple: allowMultiple,
        excludeAcceptAllOption: true,
        types: [
          {
            description: "EGM reports",
            accept: {
              "image/png": [".png"],
              "application/pdf": [".pdf"],
            },
          },
        ],
      });
      acceptFiles(await Promise.all(handles.map((handle) => handle.getFile())));
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      onError("The enhanced file picker was unavailable. Use drag and drop or try Browse again.");
    }
  };

  const canCollapse = files.length > COLLAPSED_FILE_LIMIT;
  const visibleFiles = canCollapse && !expanded ? files.slice(0, COLLAPSED_FILE_LIMIT) : files;

  return (
    <section className="upload-field" aria-label={label}>
      <div className="field-label">{label}</div>
      <button
        className={`drop-zone${dragging ? " is-dragging" : ""}`}
        type="button"
        onClick={() => void browseFiles()}
        onDragEnter={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragOver={(event) => event.preventDefault()}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          acceptFiles(event.dataTransfer.files);
        }}
      >
        <Upload aria-hidden="true" size={21} />
        <span className="drop-zone-copy">
          <strong>Drag and drop files here</strong>
          <small>PNG or PDF · 25 MB per file</small>
        </span>
        <span className="browse-action">Browse</span>
      </button>
      <input
        ref={inputRef}
        className="visually-hidden"
        type="file"
        accept=".png,.pdf,image/png,application/pdf"
        multiple={allowMultiple}
        onChange={(event) => event.target.files && acceptFiles(event.target.files)}
      />
      {files.length > 0 && (
        <div className="file-list-region" aria-live="polite">
          {canCollapse && (
            <div className="file-list-toolbar">
              <span>{expanded ? `${files.length} files` : `${COLLAPSED_FILE_LIMIT} of ${files.length} shown`}</span>
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setExpanded((current) => !current)}
              >
                {expanded ? "Collapse" : "Show all"}
                {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              </button>
            </div>
          )}
          <div className="file-list">
            {visibleFiles.map((file, position) => (
              <div className="file-card" key={file.name.toLocaleLowerCase()}>
                <FileText aria-hidden="true" size={17} />
                <span className="file-card-copy">
                  <strong title={file.name}>{file.name}</strong>
                  <small>{formatFileSize(file.size)}</small>
                </span>
                <button
                  className="icon-button file-remove"
                  type="button"
                  aria-label={`Remove ${file.name}`}
                  onClick={() => removeFile(position)}
                >
                  <X size={15} />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
