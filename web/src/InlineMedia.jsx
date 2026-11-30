import React from 'react'

export default function InlineMedia({ children, className = '', ...attributes }) {
  return <span className={className ? `inline-media ${className}` : 'inline-media'} {...attributes}>{children}</span>
}
