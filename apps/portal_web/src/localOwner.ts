// Consume before Vue Router captures the initial location.
// The local launcher grants one browser tab access. Never put its token in the OIDC return URL.
if (location.origin === 'http://localhost:8890' && /^#owner=[A-Za-z0-9_-]{43}$/.test(location.hash)) {
  sessionStorage.setItem('lab-owner', location.hash.slice(7))
  history.replaceState(history.state, '', location.pathname + location.search)
}
