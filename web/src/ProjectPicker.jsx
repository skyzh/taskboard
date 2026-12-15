import React from 'react'
import Dropdown from './Dropdown.jsx'

export default function ProjectPicker({ projects, value, allProjects, onChange }) {
  const options = projects.map(project => [project.prefix, project.title, <span>{project.title}</span>])
  if (allProjects) options.unshift(['all', 'All projects', <span>All projects</span>])
  return (
    <div className="project-switcher embedded-picker">
      <Dropdown label="Project" value={value} placeholder="Choose project" options={options} onChange={onChange} />
    </div>
  )
}
