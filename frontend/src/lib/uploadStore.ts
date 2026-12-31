interface StoredUpload {
  name: string;
  type: string;
  lastModified: number;
  data: Blob;
}

interface PendingUploadRecord {
  sessionId: string;
  savedAt?: number;
  recordings: StoredUpload[];
  references: StoredUpload[];
}

export interface PendingUploads {
  recordings: File[];
  references: File[];
}

const DATABASE_NAME = "egm-digitizer-browser-state";
const DATABASE_VERSION = 1;
const STORE_NAME = "pending-uploads";
/** Selections left behind by closed tabs are removed after this long: they may hold patient data. */
const ABANDONED_AFTER_MS = 60 * 60 * 1000;

/** Open the small browser database used only to survive a page refresh. */
function openDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = window.indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE_NAME)) {
        request.result.createObjectStore(STORE_NAME, { keyPath: "sessionId" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Browser upload storage failed."));
  });
}

/** Resolve one IndexedDB request with its typed result. */
function requestResult<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Browser upload storage failed."));
  });
}

/** Wait until a browser storage transaction is fully committed. */
function transactionComplete(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error ?? new Error("Browser upload storage failed."));
    transaction.onabort = () => reject(transaction.error ?? new Error("Browser upload storage was aborted."));
  });
}

/** Convert a browser File into an explicitly restorable IndexedDB record. */
function storeFile(file: File): StoredUpload {
  return {
    name: file.name,
    type: file.type,
    lastModified: file.lastModified,
    data: file,
  };
}

/** Rebuild a real File object so multipart uploads behave identically after refresh. */
function restoreFile(stored: StoredUpload): File {
  return new File([stored.data], stored.name, {
    type: stored.type,
    lastModified: stored.lastModified,
  });
}

/** Delete the stored selections of other tabs that have not changed for a while. */
async function removeAbandonedUploads(database: IDBDatabase, sessionId: string): Promise<void> {
  const transaction = database.transaction(STORE_NAME, "readwrite");
  const store = transaction.objectStore(STORE_NAME);
  const records = await requestResult(store.getAll() as IDBRequest<PendingUploadRecord[]>);
  for (const record of records) {
    if (record.sessionId !== sessionId && Date.now() - (record.savedAt ?? 0) > ABANDONED_AFTER_MS) {
      store.delete(record.sessionId);
    }
  }
  await transactionComplete(transaction);
}

/** Restore pending EGM and reference selections for this browser-tab session. */
export async function loadPendingUploads(sessionId: string): Promise<PendingUploads> {
  const database = await openDatabase();
  try {
    await removeAbandonedUploads(database, sessionId);
    const transaction = database.transaction(STORE_NAME, "readonly");
    const stored = await requestResult(
      transaction.objectStore(STORE_NAME).get(sessionId) as IDBRequest<PendingUploadRecord | undefined>,
    );
    return {
      recordings: stored?.recordings.map(restoreFile) ?? [],
      references: stored?.references.map(restoreFile) ?? [],
    };
  } finally {
    database.close();
  }
}

/** Persist or clear pending selections without storing reconstructed signals. */
export async function savePendingUploads(
  sessionId: string,
  recordings: File[],
  references: File[],
): Promise<void> {
  const database = await openDatabase();
  try {
    const transaction = database.transaction(STORE_NAME, "readwrite");
    const store = transaction.objectStore(STORE_NAME);
    if (recordings.length === 0 && references.length === 0) {
      store.delete(sessionId);
    } else {
      const record: PendingUploadRecord = {
        sessionId,
        savedAt: Date.now(),
        recordings: recordings.map(storeFile),
        references: references.map(storeFile),
      };
      store.put(record);
    }
    await transactionComplete(transaction);
  } finally {
    database.close();
  }
}
