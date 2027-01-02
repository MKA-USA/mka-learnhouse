import React from 'react'
import { Checkbox } from '@/components/ui/checkbox'
import { Label } from '@/components/ui/label'
import type { Option } from './logic'

/** A short scrolling checkbox list with its own legend. Shared by the audience panel and the campaign editor. */
export function Multi(props: { legend: string; options: Option[]; value: string[]; disabled: boolean; loading: boolean; onToggle: (_key: string) => void }) {
  return (
    <fieldset className="min-w-0">
      <legend className="text-sm font-medium text-gray-800 mb-2">{props.legend}</legend>
      <div className="max-h-48 overflow-y-auto space-y-1.5 pe-1">
        {props.loading && <p className="text-xs text-gray-400">Loading...</p>}
        {props.options.map((o) => {
          const id = `mka-aud-${props.legend}-${o.key}`
          return (
            <div key={o.key} className="flex items-center gap-2">
              <Checkbox id={id} checked={props.value.includes(o.key)} onCheckedChange={() => props.onToggle(o.key)} disabled={props.disabled} />
              <Label htmlFor={id} className="font-normal text-sm">{o.label}</Label>
            </div>
          )
        })}
      </div>
    </fieldset>
  )
}
