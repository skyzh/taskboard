const goalPreview = document.querySelector('.goal-preview')
const goalDays = Array.from(goalPreview.querySelectorAll('.goal-preview-day'))
const dateControls = goalPreview.querySelector('.goal-preview-controls')
const dateButtons = Array.from(dateControls.querySelectorAll('[aria-pressed]'))

dateControls.hidden = false
dateButtons.forEach((button, index) => button.addEventListener('click', () => {
  goalDays.forEach((day, position) => { day.inert = position !== index })
  dateButtons.forEach((date, position) => date.setAttribute('aria-pressed', String(position === index)))
}))
