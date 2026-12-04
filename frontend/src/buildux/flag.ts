const KEY = 'surgicalai:buildUx'

/** On unless the user set localStorage['surgicalai:buildUx'] = 'off'. */
export function isBuildUxEnabled(): boolean {
  try {
    if (typeof localStorage === 'undefined') return true
    return localStorage.getItem(KEY) !== 'off'
  } catch {
    return true
  }
}
