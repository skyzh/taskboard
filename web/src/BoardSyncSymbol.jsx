import React, { useLayoutEffect, useRef } from 'react'
import { CircleAlert, Clock3 } from 'lucide-react'

// Both outlines have four cubic segments so the visible stroke can change shape in place.
const ring = [8, 5.07, 5.2, 6.69, 3.65, 9.84, 4.07, 13.04, 4.49, 16.25, 6.8, 18.89, 9.93, 19.73,
  13.05, 20.56, 16.38, 19.44, 18.35, 16.87, 20.32, 14.3, 20.55, 10.8, 18.93, 8]
const check = [5, 12, 5.8, 12.8, 6.7, 13.7, 7.5, 14.5, 8.3, 15.3, 9.2, 16.2, 10, 17,
  11.5, 15.5, 13, 14, 14.5, 12.5, 16, 11, 17.5, 9.5, 19, 8]
const spinDuration = 820
const morphDuration = 300

function outline([x, y, ...curves]) {
  return `M ${x} ${y} C ${curves.join(' ')}`
}

const ringOutline = outline(ring)
const checkOutline = outline(check)

function morphStroke(stroke, angle, motion) {
  const started = performance.now()
  let frame
  function settle() {
    cancelAnimationFrame(frame)
    stroke.setAttribute('d', checkOutline)
    stroke.style.removeProperty('transform')
  }
  function draw(now) {
    const elapsed = Math.min(1, Math.max(0, (now - started) / morphDuration))
    if (elapsed === 1) {
      settle()
      return
    }
    const progress = 1 - (1 - elapsed) ** 3
    stroke.setAttribute('d', outline(ring.map((value, index) => value + (check[index] - value) * progress)))
    stroke.style.transform = `rotate(${(angle - 360) * (1 - progress)}deg)`
    frame = requestAnimationFrame(draw)
  }
  draw(started)
  motion.addEventListener('change', settle, { once: true })
  return () => {
    cancelAnimationFrame(frame)
    stroke.style.removeProperty('transform')
    motion.removeEventListener('change', settle)
  }
}

export default function BoardSyncSymbol({ state }) {
  const path = useRef(null)
  const lastAngle = useRef(null)

  useLayoutEffect(() => {
    const stroke = path.current
    const angle = lastAngle.current
    lastAngle.current = null
    if (!stroke) return
    const motion = window.matchMedia('(prefers-reduced-motion: no-preference)')
    if (state === 'success') {
      stroke.setAttribute('d', checkOutline)
      if (angle != null && motion.matches) return morphStroke(stroke, angle, motion)
      return
    }

    stroke.setAttribute('d', ringOutline)
    let animation
    function updateSpin() {
      animation?.cancel()
      animation = motion.matches ? stroke.animate(
        [{ transform: 'rotate(0deg)' }, { transform: 'rotate(360deg)' }],
        { duration: spinDuration, iterations: Infinity },
      ) : null
    }
    updateSpin()
    motion.addEventListener('change', updateSpin)
    return () => {
      if (animation?.currentTime != null) lastAngle.current = (animation.currentTime % spinDuration) * 360 / spinDuration
      animation?.cancel()
      motion.removeEventListener('change', updateSpin)
    }
  }, [state])

  const iconProps = { className: 'board-sync-symbol', 'data-sync-state': state, 'aria-hidden': true }
  if (state === 'expired') return <Clock3 size={17} {...iconProps} />
  if (state === 'error') return <CircleAlert size={17} {...iconProps} />
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...iconProps}>
      <path ref={path} d={state === 'success' ? checkOutline : ringOutline} />
    </svg>
  )
}
