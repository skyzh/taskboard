import React, { useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { Markdown } from './Markdown.jsx'
import { LoadMore, ResourceStatus, Timestamp } from './shared.jsx'
import { CompactSiteCredit, defaultSiteBranding, hasCompactSiteCredit, SiteCreditFooter } from './SiteBranding.jsx'

const indexPath = '/public/knowledge'
const publicId = /^[0-9a-f]{32}$/

export function PublicKnowledgeAttachments({ attachments, label = 'Published attachments' }) {
  const files = attachments?.filter(file => publicId.test(file.id))
  if (!files?.length) return null
  return <ul aria-label={label}>
    {files.map(file => <li key={file.id}><a href={file.download_url}>{file.filename}</a></li>)}
  </ul>
}

function SearchPublished({ query, onSearch }) {
  const [draft, setDraft] = useState(query)
  return <form className="knowledge-browse-controls" role="search" onSubmit={event => {
    event.preventDefault()
    onSearch(draft.trim())
  }}>
    <label>Search published Knowledge <input type="search" value={draft} maxLength={160}
      onChange={event => setDraft(event.target.value)} /></label>
    <button>Search</button>
  </form>
}

function PublishedIndex() {
  const [params, setParams] = useSearchParams()
  const query = params.get('q') || ''
  const page = useLoadedPages(indexPath, { q: query }, 0, { limit: 20 })
  return <>
    <h1>Published Knowledge</h1>
    <SearchPublished key={query} query={query} onSearch={value => setParams(value ? { q: value } : {})} />
    <ResourceStatus resource={page} label="published knowledge" />
    {page.data?.items.length === 0 && <p className="section-message">{query
      ? 'No published entries match your search.' : 'No entries have been published.'}</p>}
    {page.data?.items.length > 0 && <ul className="knowledge-list" aria-label="Published entries" role="list">
      {page.data.items.filter(entry => publicId.test(entry.id)).map(entry => (
        <li className="panel" key={entry.id}>
          <h2><Link to={queryPath(`${indexPath}/${entry.id}`, { q: query })}>{entry.title}</Link></h2>
          {entry.excerpt && <p>{entry.excerpt}</p>}
          {entry.published_at && <p className="knowledge-last-activity">Published <Timestamp at={entry.published_at} /></p>}
        </li>
      ))}
    </ul>}
    <LoadMore page={page} label="published entries" />
  </>
}

function PublishedEntry({ id, siteName }) {
  const [params] = useSearchParams()
  const path = publicId.test(id) ? `${indexPath}/${id}` : null
  const entry = useResource(path)
  const data = entry.data
  useEffect(() => {
    if (data?.title) {
      document.title = `${data.title} — ${siteName === defaultSiteBranding.name ? 'Published Knowledge' : siteName}`
    }
  }, [data?.title, siteName])

  return <>
    <Link to={queryPath(indexPath, { q: params.get('q') })}>All published entries</Link>
    {!path || entry.error?.status === 404 ? <h1>Published entry unavailable</h1> : <>
      <ResourceStatus resource={entry} label="published entry" />
      {data && <article className="panel">
        <h1>{data.title}</h1>
        {data.published_at && <p className="knowledge-last-activity">Published <Timestamp at={data.published_at} /></p>}
        <Markdown text={data.body} links={false} />
        <PublicKnowledgeAttachments attachments={data.attachments} />
      </article>}
    </>}
  </>
}

export default function PublicKnowledge({ branding = defaultSiteBranding }) {
  const { id } = useParams()
  useEffect(() => {
    document.title = `Published Knowledge — ${branding.name}`
  }, [id, branding.name])
  return <>
    <main aria-label="Published Knowledge">
      <section className="main-content knowledge">
        {hasCompactSiteCredit(branding.credit) && <header className="site-name-block">
          <strong>{branding.name}</strong>
          <CompactSiteCredit credit={branding.credit} />
        </header>}
        {id ? <PublishedEntry key={id} id={id} siteName={branding.name} /> : <PublishedIndex />}
      </section>
    </main>
    <SiteCreditFooter credit={branding.credit} />
  </>
}
