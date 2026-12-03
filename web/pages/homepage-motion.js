const reviewLoop = document.querySelector('.review-loop')
const motionToggle = reviewLoop.querySelector('.loop-motion-toggle')
motionToggle.hidden = false
motionToggle.addEventListener('click', () => {
  const paused = reviewLoop.classList.toggle('is-paused')
  motionToggle.textContent = paused ? 'Resume animation' : 'Pause animation'
})

const observer = new IntersectionObserver(entries => {
  if (!entries.some(entry => entry.isIntersecting)) return
  reviewLoop.classList.add('is-visible')
  observer.disconnect()
}, { threshold: 0.5 })

observer.observe(reviewLoop)

const goalPreview = document.querySelector('.goal-preview')
const goalDays = Array.from(goalPreview.querySelectorAll('.goal-preview-day'))
const dateControls = goalPreview.querySelector('.goal-preview-controls')
const dateButtons = Array.from(dateControls.querySelectorAll('[aria-pressed]'))
const dateMotion = dateControls.querySelector('.goal-preview-motion')
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')
let currentDay = 0
let previewVisible = false
let pausedDates = false
let dateTimer

function showGoalDay(index) {
  currentDay = index
  goalDays.forEach((day, position) => { day.inert = position !== index })
  dateButtons.forEach((button, position) => button.setAttribute('aria-pressed', String(position === index)))
}

function scheduleGoalDay() {
  clearTimeout(dateTimer)
  if (!previewVisible || pausedDates || reducedMotion.matches || document.hidden) return
  dateTimer = setTimeout(() => {
    showGoalDay((currentDay + 1) % goalDays.length)
    scheduleGoalDay()
  }, 6200)
}

function setDatesPaused(paused) {
  pausedDates = paused
  dateMotion.textContent = paused ? 'Play dates' : 'Pause dates'
  scheduleGoalDay()
}

dateControls.hidden = false
dateButtons.forEach((button, index) => button.addEventListener('click', () => {
  setDatesPaused(true)
  showGoalDay(index)
}))
dateMotion.addEventListener('click', () => setDatesPaused(!pausedDates))
reducedMotion.addEventListener('change', scheduleGoalDay)
document.addEventListener('visibilitychange', scheduleGoalDay)
new IntersectionObserver(([entry]) => {
  previewVisible = entry.isIntersecting
  scheduleGoalDay()
}, { threshold: 0.5 }).observe(goalPreview)
