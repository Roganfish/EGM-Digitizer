/** Merge selected files case-insensitively and replace duplicates in place. */
export function mergeUniqueFiles(current: File[], incoming: Iterable<File>): File[] {
  const merged = [...current];
  const positions = new Map(merged.map((file, index) => [file.name.toLocaleLowerCase(), index]));
  for (const file of incoming) {
    const identity = file.name.toLocaleLowerCase();
    const existing = positions.get(identity);
    if (existing === undefined) {
      positions.set(identity, merged.length);
      merged.push(file);
    } else {
      merged[existing] = file;
    }
  }
  return merged;
}

/** Format file sizes with compact binary units for upload cards. */
export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

