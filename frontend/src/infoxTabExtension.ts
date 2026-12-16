const channel = 'summarytovideo-infox'

export interface EditorTab {
  isClosed(): boolean | Promise<boolean>
  showHome(): void | Promise<void>
  openProject(url: string): void | Promise<void>
  close(): void
}

type Command = { action: 'create' } |
  { action: 'closed' | 'home' | 'close'; tabId: number } |
  { action: 'project'; tabId: number; url: string }

export class ExtensionTabRequestUnconfirmed extends Error {}

function request<T>(command: Command): Promise<T> {
  return new Promise((resolve, reject) => {
    const id = crypto.randomUUID()
    const origin = window.location.origin
    function finish() {
      window.removeEventListener('message', receive)
      window.clearTimeout(timeout)
    }
    function receive(event: MessageEvent) {
      const { data } = event
      if (event.source !== window || event.origin !== origin || data?.channel !== channel ||
          data.kind !== 'response' || data.id !== id) return
      finish()
      if (data.response?.ok === true) resolve(data.response.value)
      else if (data.response?.ok === false) reject(new Error('InfoX tab request failed'))
      else reject(new ExtensionTabRequestUnconfirmed('InfoX tab response was lost'))
    }
    const timeout = window.setTimeout(() => {
      finish()
      reject(new ExtensionTabRequestUnconfirmed('InfoX tab request timed out'))
    }, 5000)
    window.addEventListener('message', receive)
    window.postMessage({ channel, kind: 'request', id, command }, origin)
  })
}

export function reserveExtensionTab(): Promise<EditorTab> | undefined {
  let available = false
  const detect = () => { available = true }
  document.addEventListener(`${channel}:available`, detect)
  document.dispatchEvent(new Event(`${channel}:probe`))
  document.removeEventListener(`${channel}:available`, detect)
  if (!available) return

  return request<number>({ action: 'create' }).then(tabId => {
    if (!Number.isInteger(tabId)) throw new Error('InfoX tab was not created')
    return {
      isClosed: () => request<boolean>({ action: 'closed', tabId }),
      showHome: () => request<void>({ action: 'home', tabId }),
      openProject: url => request<void>({ action: 'project', tabId, url }),
      close: () => { void request<void>({ action: 'close', tabId }).catch(() => {}) },
    }
  })
}
