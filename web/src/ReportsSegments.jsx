import React from 'react'
import * as ToggleGroup from '@radix-ui/react-toggle-group'

export default function ReportsSegments({ label, value, options, onChange, className = '' }) {
  return (
    <ToggleGroup.Root type="single" className={`report-segments ${className}`.trim()} aria-label={label}
      value={value} onValueChange={next => { if (next) onChange(next) }}>
      {options.map(option => (
        <ToggleGroup.Item key={option.value} value={option.value}>{option.label}</ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  )
}
