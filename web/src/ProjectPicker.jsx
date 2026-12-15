import React from 'react'
import Dropdown from './Dropdown.jsx'

export function ProjectIcon({ project }) {
  return project.icon_url && <img key={project.icon_url} src={project.icon_url} alt="" width="16" height="16"
    className="project-icon" onError={event => { event.currentTarget.hidden = true }} />
}

export default function ProjectPicker({ projects, value, allProjects, onChange }) {
  const options = projects.map(project => [project.prefix, project.title, <span><ProjectIcon project={project} />{project.title}</span>])
  if (allProjects) options.unshift(['all', 'All projects', <span>All projects</span>])
  return (
    <div className="project-switcher embedded-picker" onKeyDown={event => {
      if (event.key !== 'Tab') return
      const picker = event.currentTarget
      // Let Tab choose its native destination before dismissing the popover.
      requestAnimationFrame(() => {
        if (!picker.contains(document.activeElement)) picker.querySelector(':popover-open')?.hidePopover()
      })
    }}>
      <Dropdown label="Project" value={value} placeholder="Choose project" options={options} onChange={onChange} />
    </div>
  )
}
