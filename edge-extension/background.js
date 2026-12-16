const infoxHome = 'https://infox2.infomaxai.com/studio/home'
const projectUrl = /^https:\/\/infox2\.infomaxai\.com\/studio\/library\/videos\/[A-Za-z0-9_-]{1,128}\?chatboxView=script$/
const waitingTabKey = tabId => `waiting-tab:${tabId}`

function isAppPage(sender) {
  if (!sender.tab || sender.frameId !== 0 || !sender.url) return false
  const url = new URL(sender.url)
  return url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname) &&
    Number(url.port) >= 8765 && Number(url.port) <= 8775 && url.pathname === '/'
}

async function handle(command, appTab) {
  if (command.action === 'create') {
    const tab = await chrome.tabs.create({
      url: 'about:blank', active: false, windowId: appTab.windowId, openerTabId: appTab.id,
    })
    const key = waitingTabKey(tab.id)
    try {
      await chrome.storage.session.set({ [key]: appTab.id })
    } catch (error) {
      await chrome.tabs.remove(tab.id)
      throw error
    }
    return tab.id
  }

  if (!Number.isInteger(command.tabId)) throw new Error('Invalid tab')
  const key = waitingTabKey(command.tabId)
  const owner = (await chrome.storage.session.get(key))[key]
  if (command.action === 'closed') return owner !== appTab.id
  if (owner !== appTab.id) throw new Error('Tab belongs to another page')

  switch (command.action) {
    case 'home':
      await chrome.tabs.update(command.tabId, { url: infoxHome })
      break
    case 'project':
      if (typeof command.url !== 'string' || !projectUrl.test(command.url)) throw new Error('Invalid InfoX project URL')
      await chrome.tabs.update(command.tabId, { url: command.url, active: true })
      await chrome.storage.session.remove(key).catch(() => {})
      break
    case 'close':
      await chrome.tabs.remove(command.tabId)
      break
    default:
      throw new Error('Unknown action')
  }
}

chrome.runtime.onMessage.addListener((command, sender, reply) => {
  if (!command || !isAppPage(sender)) return false
  handle(command, sender.tab).then(value => reply({ ok: true, value }), () => reply({ ok: false }))
  return true
})

chrome.tabs.onRemoved.addListener(tabId => {
  void chrome.storage.session.remove(waitingTabKey(tabId)).catch(() => {})
})
