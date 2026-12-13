// The rehearsal is local. The full tour and evidence links are read-only.
const historyRows = [
  ['prism', 'Prism', 'Keep saved project links working. Check the default page separately.'],
  ['gauge', 'Gauge', 'The old test expects a different landing page. Please cover both paths.'],
  ['prism', 'Prism', 'Updated the test for the home URL and kept the saved-link check.', 'Read the fix', 'https://github.com/skyzh/taskboard/pull/234/commits/6d089198668ddb6cc9f6e7d8f1070e7f2f706e02'],
  ['gauge', 'Gauge', 'Approved. Prism merged the change and the main branch passed.', 'See the checks', 'https://github.com/skyzh/taskboard/actions/runs/45337609367'],
]
const scenes = [
  ['Your request', 'Give Prism a task.', '“When I open the dashboard, show all my projects. Keep saved links pointing to the project I chose.”', 'Replay a real change. Your choices stay in this tab.', 'Open', [['Hand off to Prism', 1]]],
  ['Independent review', 'Would you ship it?', 'Prism opened a pull request. Gauge found that the test still expects the old home screen.', 'Try deciding what should happen before this change goes out.', 'Needs changes', [['Ask for a new test', 2], ['Ship it anyway', 4]]],
  ['Checkpoint', 'A new session can take over.', 'Prism saved the fix on the ticket. The test now checks the home URL and a saved project link separately.', 'Gauge can follow the checkpoint to the exact change. What would you check next?', 'Review requested', [['Check the result', 3], ['Back', 1]]],
  ['Outcome', 'Both paths are covered.', 'Gauge approved the fix. Prism merged PR #234 and the checks passed on the main branch.', 'The ticket keeps the request, review and proof together. Try the same handoff in your repository.', 'Done', [['Get the prompts', -1], ['Back', 2]]],
  ['Review still open', 'What would catch a regression?', 'A test for the old page can’t tell you whether the new default works. And changing the default could break a saved link.', 'In the real review, Gauge asked for both paths to be checked. No release happens in this demo.', 'Needs changes', [['Request both checks', 2], ['Back', 1]]],
]
const get = id => document.getElementById(id)
function show(index, focus = true) {
  if (index === -1) {
    get('prompts').scrollIntoView()
    document.querySelector('#prompts h2').focus({ preventScroll: true })
    return
  }
  const [name, title, body, hint, status, actions] = scenes[index]
  get('progress').textContent = '0' + (index === 4 ? 2 : index + 1) + ' / 04 · ' + name
  get('lesson').textContent = title
  const description = document.createElement('p')
  description.textContent = body
  const tip = document.createElement('p')
  tip.textContent = hint
  get('scene').replaceChildren(get('lesson'), description, tip)
  get('status').textContent = status
  const count = index === 4 ? 2 : index + 1
  get('history').replaceChildren(...historyRows.slice(0, count).map(([id, name, note, label, url]) => {
    const item = document.createElement('li')
    const avatar = document.createElement('img')
    avatar.src = `./assets/squad-${id}.svg`
    avatar.alt = ''
    const author = document.createElement('b')
    author.textContent = name
    item.append(avatar, author, note)
    if (url) {
      const proof = document.createElement('a')
      proof.href = url
      proof.textContent = label
      item.append(proof)
    }
    return item
  }))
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

document.querySelectorAll('article, .command').forEach(article => {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = article.matches('.command') ? 'Copy command' : 'Copy prompt'
  button.setAttribute('aria-live', 'polite')
  const prompt = article.querySelector('p, code')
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
    setTimeout(() => { button.textContent = article.matches('.command') ? 'Copy command' : 'Copy prompt' }, 3000)
  }
  article.append(button)
})
