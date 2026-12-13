// A rehearsal beside a read-only historical board. Never submit the visitor's answers.
const ticket = './demo/#/tickets/T-1406'
const activity = './demo/#/activity/events/'
const scenes = [
  ['Your request', 'Give Prism a task.', '“When I open Reports, show all my projects. Keep saved links pointing to the project I chose.”', 'Practice with a real change. Only the rehearsal responds to your choices.', ticket, [['Hand off to Prism', 1]]],
  ['Independent review', 'Would you ship it?', 'Prism opened a pull request. Gauge found that the test still expects the old home screen.', 'Try deciding what should happen before this change goes out.', activity + '2', [['Ask for a new test', 2], ['Ship it anyway', 4]]],
  ['Checkpoint', 'A new session can take over.', 'Prism saved the fix on the ticket. The test now checks the home URL and a saved project link separately.', 'Gauge can follow the checkpoint to the exact change. What would you check next?', activity + '3', [['Check the result', 3], ['Back', 1]]],
  ['Outcome', 'Both paths are covered.', 'Gauge approved the fix. Prism merged PR #234 and the checks passed on the main branch.', 'The ticket keeps the request, review and proof together. Try the same handoff in your repository.', activity + '5', [['Get the prompts', -1], ['Back', 2]]],
  ['Review still open', 'What would catch a regression?', 'A test for the old page can’t tell you whether the new default works. And changing the default could break a saved link.', 'In the real review, Gauge asked for both paths to be checked. No release happens in this demo.', activity + '2', [['Request both checks', 2], ['Back', 1]]],
]
const get = id => document.getElementById(id)
function show(index, focus = true) {
  if (index === -1) {
    document.querySelector('#prompts h2').focus()
    return
  }
  const [name, title, body, hint, url, actions] = scenes[index]
  get('progress').textContent = '0' + (index === 4 ? 2 : index + 1) + ' / 04 · ' + name
  get('lesson').textContent = title
  const description = document.createElement('p')
  description.textContent = body
  const tip = document.createElement('p')
  tip.textContent = hint
  get('scene').replaceChildren(get('lesson'), description, tip)
  get('where').textContent = index ? 'Activity' : 'T-1406'
  get('open').href = url
  if (focus) document.querySelector('iframe').src = url
  get('actions').replaceChildren(...actions.map(([label, next], i) => {
    const button = document.createElement('button')
    button.type = 'button'
    if (!i) button.className = 'primary'
    button.textContent = label
    button.onclick = () => show(next)
    return button
  }))
  if (focus) get('lesson').focus({ preventScroll: true })
}
get('reset').onclick = () => show(0)
show(0, false)

document.querySelectorAll('article').forEach(article => {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = 'Copy prompt'
  button.setAttribute('aria-live', 'polite')
  const prompt = article.querySelector('p')
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(prompt.textContent)
      button.textContent = 'Copied ✓'
    } catch {
      const range = document.createRange()
      range.selectNodeContents(prompt)
      window.getSelection().removeAllRanges()
      window.getSelection().addRange(range)
      button.textContent = 'Selected · copy manually'
    }
    setTimeout(() => { button.textContent = 'Copy prompt' }, 3000)
  }
  article.append(button)
})
