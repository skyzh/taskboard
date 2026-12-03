import React from 'react'

export default function ReportsLayout({ children, sidebar, contentClassName, contentRef, onContentClickCapture }) {
  return (
    <div className={`reports-layout${sidebar ? ' with-sidebar' : ''}`}>
      <div className={`reports-owners${contentClassName ? ` ${contentClassName}` : ''}`}
        ref={contentRef} onClickCapture={onContentClickCapture}>
        {children}
      </div>
      {sidebar}
    </div>
  )
}
