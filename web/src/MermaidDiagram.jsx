import React, { useEffect, useState } from 'react'

export default function MermaidDiagram({ text }) {
  const [diagram, setDiagram] = useState()
  const [loadedImage, setLoadedImage] = useState(null)

  useEffect(() => {
    let current = true
    import('./mermaidRenderer.js').then(({ renderMermaid }) => renderMermaid(text)).then(
      image => { if (current) setDiagram(image) },
      () => { if (current) setDiagram(null) },
    )
    return () => { current = false }
  }, [text])

  const failed = diagram === null
  return <div className="mermaid-diagram">
    {!failed && (!diagram || loadedImage !== diagram) && <span hidden data-section-loading="" />}
    {diagram ? <div className="mermaid-viewport" role="region" aria-label={diagram.alt} tabIndex={0}>
      <img src={diagram.src} alt={diagram.alt} width={diagram.width}
        onLoad={() => setLoadedImage(diagram)} onError={() => setDiagram(null)} />
    </div> : <p className="section-message" role="status">
      {failed ? 'Couldn’t render diagram.' : 'Rendering diagram…'}
    </p>}
    <details open={failed || undefined}>
      <summary>Diagram source</summary>
      <pre><code>{text}</code></pre>
    </details>
  </div>
}
