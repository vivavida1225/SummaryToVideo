const port = Number(location.port)
if (port >= 8765 && port <= 8775 && location.pathname === '/') {
  const channel = 'summarytovideo-infox'
  document.addEventListener(`${channel}:probe`, () => {
    document.dispatchEvent(new Event(`${channel}:available`))
  })

  window.addEventListener('message', async event => {
    const { data } = event
    if (event.source !== window || event.origin !== location.origin ||
        data?.channel !== channel || data.kind !== 'request' ||
        typeof data.id !== 'string') return
    let response
    try {
      response = await chrome.runtime.sendMessage(data.command)
    } catch {
      response = { uncertain: true }
    }
    window.postMessage({ channel, kind: 'response', id: data.id, response }, location.origin)
  })
}
