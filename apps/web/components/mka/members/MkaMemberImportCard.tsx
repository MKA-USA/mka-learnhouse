'use client'
import React, { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Loader2, Upload } from 'lucide-react'
import { Button } from '@components/ui/button'
import MkaMemberImportReport from '@components/mka/members/MkaMemberImportReport'
import { importMembers, MemberImportError, type ImportReport } from '@services/mka/memberImport'

type Last = { file: File; partial: boolean; report: ImportReport }

const errorText = (e: unknown) =>
  e instanceof MemberImportError && e.detail ? e.detail : "Couldn't import the file. Please try again."

/**
 * Admin-only card: upload the Salesforce roster CSV, dry-run it, read the report, then apply the same file.
 * Apply stays disabled until a dry run of the current file with the current partial setting has been reported.
 */
export default function MkaMemberImportCard({ orgslug, token }: { orgslug: string; token: string }) {
  const queryClient = useQueryClient()
  const [file, setFile] = useState<File | null>(null)
  const [partial, setPartial] = useState(false)
  const [last, setLast] = useState<Last | null>(null)
  const [applied, setApplied] = useState<ImportReport | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const run = useMutation({
    mutationFn: (v: { file: File; partial: boolean; apply: boolean }) =>
      importMembers(orgslug, v.file, { apply: v.apply, partial: v.partial }, token),
    onSuccess: (report, v) => {
      setError(null)
      setConfirming(false)
      if (v.apply) {
        setApplied(report)
        setLast(null)
        queryClient.invalidateQueries({ queryKey: ['mka-members', orgslug] })
        queryClient.invalidateQueries({ queryKey: ['mka-member-report', orgslug] })
        queryClient.invalidateQueries({ queryKey: ['mka-member-report-courses', orgslug] })
      } else {
        setApplied(null)
        setLast({ file: v.file, partial: v.partial, report })
      }
    },
    onError: (e) => {
      setConfirming(false)
      setError(errorText(e))
    },
  })

  function reset() {
    setLast(null)
    setApplied(null)
    setConfirming(false)
    setError(null)
  }

  const busy = run.isPending
  const canApply = !!file && !!last && last.file === file && last.partial === partial && !applied
  const shown = applied ?? last?.report ?? null

  return (
    <section aria-label="Import Salesforce roster" className="mb-6 rounded-xl bg-white p-4 nice-shadow">
      <h2 className="text-base font-bold text-gray-900">Import Salesforce roster</h2>
      <p className="mb-3 text-sm text-gray-500">Upload the roster CSV and run a dry run first. Nothing is written until you apply.</p>

      <div className="space-y-3">
        <label className="block text-sm font-medium text-gray-700">
          Roster file (.csv)
          <input
            type="file"
            accept=".csv,text/csv"
            disabled={busy}
            onChange={(e) => {
              setFile(e.target.files?.[0] ?? null)
              reset()
            }}
            className="mt-1 block w-full max-w-md text-sm"
          />
        </label>

        <div>
          <label className="flex items-center gap-2 text-sm font-medium text-gray-700">
            <input
              type="checkbox"
              checked={partial}
              disabled={busy}
              onChange={(e) => {
                setPartial(e.target.checked)
                reset()
              }}
            />
            Partial (delta file)
          </label>
          <p className="ms-6 text-xs text-gray-500">Leave off for a full roster export; members missing from a full file are deactivated.</p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            className="bg-white"
            disabled={!file || busy}
            onClick={() => {
              if (file) run.mutate({ file, partial, apply: false })
            }}
          >
            {busy && !confirming && !run.variables?.apply ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Upload aria-hidden="true" />}
            Dry run
          </Button>
          <Button type="button" disabled={!canApply || busy || confirming} onClick={() => setConfirming(true)}>
            Apply import
          </Button>
        </div>

        {confirming && last ? (
          <div role="alertdialog" aria-label="Confirm import" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-gray-900">
            <p>
              Apply this import? It will create {last.report.created.toLocaleString('en-US')}, update {last.report.updated.toLocaleString('en-US')} and
              deactivate {last.report.deactivated.toLocaleString('en-US')} members.
            </p>
            <div className="mt-2 flex gap-2">
              <Button type="button" disabled={busy} onClick={() => file && run.mutate({ file, partial, apply: true })}>
                {busy ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
                Confirm and apply
              </Button>
              <Button type="button" variant="outline" className="bg-white" disabled={busy} onClick={() => setConfirming(false)}>
                Cancel
              </Button>
            </div>
          </div>
        ) : null}

        {error ? (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        ) : null}
      </div>

      {shown ? <MkaMemberImportReport report={shown} /> : null}
    </section>
  )
}
