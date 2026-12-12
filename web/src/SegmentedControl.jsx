import React from 'react'
import * as ToggleGroup from '@radix-ui/react-toggle-group'
import './segmented.css'

export default function SegmentedControl({ label, value, options, onChange, className = '', selectedRef }) {
  return (
    <ToggleGroup.Root type="single" role="radiogroup" className={`segmented-control ${className}`.trim()} aria-label={label}
      value={value} onValueChange={next => { if (next) onChange(next) }}>
      {options.map(option => (
        <ToggleGroup.Item key={option.value} value={option.value} ref={option.value === value ? selectedRef : undefined}>
          {option.label}
        </ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  )
}
