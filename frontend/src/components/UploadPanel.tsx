import { useEffect, useRef, useState } from 'react'

interface UploadPanelProps {
  isUploading: boolean
  isIndexing: boolean
  uploadProgress: number
  uploadingFilename: string | null
  onUpload: (file: File) => Promise<boolean>
}

const ACCEPTED_TYPES = '.pdf,.docx,.txt'
const ALLOWED_EXTENSIONS = new Set(['pdf', 'docx', 'txt'])

export function UploadPanel({
  isUploading,
  isIndexing,
  uploadProgress,
  uploadingFilename,
  onUpload,
}: UploadPanelProps) {
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!error) return

    const timeoutId = window.setTimeout(() => setError(null), 8000)
    return () => window.clearTimeout(timeoutId)
  }, [error])

  function clearSelection() {
    setSelectedFile(null)
    setIsDragging(false)
    setError(null)
    if (inputRef.current) inputRef.current.value = ''
  }

  function chooseFile(file: File | undefined) {
    setError(null)
    if (!file) return

    const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
    if (!ALLOWED_EXTENSIONS.has(extension)) {
      clearSelection()
      setError('Choose a PDF, DOCX, or TXT file.')
      return
    }

    setSelectedFile(file)
  }

  async function submitUpload() {
    if (!selectedFile || isUploading) return
    try {
      await onUpload(selectedFile)
    } finally {
      clearSelection()
    }
  }

  return (
    <section className="upload-section" aria-labelledby="upload-documents-title">
      <div className="sidebar-section-heading">
        <div>
          <h2 id="upload-documents-title">Add documents</h2>
          <p>PDF, DOCX, or TXT files</p>
        </div>
        <span className="upload-heading-icon" aria-hidden="true">
          <svg viewBox="0 0 20 20">
            <path d="M10 13V3m0 0L6.5 6.5M10 3l3.5 3.5M4 12v4h12v-4" />
          </svg>
        </span>
      </div>

      <div
        className={`upload-dropzone ${isDragging ? 'upload-dropzone--dragging' : ''} ${selectedFile ? 'upload-dropzone--selected' : ''}`}
        onDragOver={(event) => {
          event.preventDefault()
          if (!isUploading) setIsDragging(true)
        }}
        onDragLeave={(event) => {
          if (
            !(event.relatedTarget instanceof Node) ||
            !event.currentTarget.contains(event.relatedTarget)
          ) {
            setIsDragging(false)
          }
        }}
        onDrop={(event) => {
          event.preventDefault()
          setIsDragging(false)
          chooseFile(event.dataTransfer.files[0])
        }}
      >
        <input
          ref={inputRef}
          id="knowledge-file-input"
          className="sr-only"
          type="file"
          accept={ACCEPTED_TYPES}
          disabled={isUploading || isIndexing}
          onChange={(event) => chooseFile(event.target.files?.[0])}
        />
        <span className="upload-drop-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M12 15V4m0 0L8 8m4-4 4 4M5 14v5h14v-5" />
          </svg>
        </span>
        <p>
          {selectedFile ? (
            <strong title={selectedFile.name}>Selected: {selectedFile.name}</strong>
          ) : (
            <>
              <label htmlFor="knowledge-file-input">Choose file</label>
              <span> or drop it here</span>
            </>
          )}
        </p>
        {selectedFile && (
          <>
            <span className="selected-file-size">
              {(selectedFile.size / 1024).toFixed(1)} KB
            </span>
            <button
              className="remove-selected-file"
              type="button"
              onClick={clearSelection}
              disabled={isUploading}
            >
              × Remove
            </button>
          </>
        )}
      </div>

      <button
        className="sidebar-upload-button"
        type="button"
        disabled={!selectedFile || isUploading || isIndexing}
        onClick={submitUpload}
      >
        {isIndexing ? 'Indexing…' : isUploading ? 'Uploading…' : 'Upload document'}
      </button>

      {(isUploading || isIndexing) && uploadingFilename && (
        <div className="sidebar-upload-progress" role="status" aria-live="polite">
          <div className="upload-progress-label">
            <span title={uploadingFilename}>
              {isIndexing ? `Indexing ${uploadingFilename}` : uploadingFilename}
            </span>
            <span>{isIndexing ? 'Local model' : `${uploadProgress}%`}</span>
          </div>
          <div
            className={`upload-progress-track ${isIndexing ? 'upload-progress-track--indeterminate' : ''}`}
            role="progressbar"
            aria-label={isIndexing ? 'Document indexing progress' : 'Upload progress'}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={isIndexing ? undefined : uploadProgress}
          >
            <span style={isIndexing ? undefined : { width: `${uploadProgress}%` }} />
          </div>
        </div>
      )}

      {error && (
        <div className="upload-inline-error" role="alert">
          <span>{error}</span>
          <button
            type="button"
            aria-label="Dismiss upload error"
            onClick={() => setError(null)}
          >
            ×
          </button>
        </div>
      )}
    </section>
  )
}
