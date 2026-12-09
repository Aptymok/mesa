/* Public runtime configuration. Values are injected by the GitHub Pages build. Never put credentials here. */
const publicEnvironment = window.MESA_PUBLIC_CONFIG || {};
const mesaCallbackUrl = window.location.origin + window.location.pathname;
window.MESA_CONFIG = Object.freeze({
  apiBaseUrl: typeof publicEnvironment.apiBaseUrl === "string" ? publicEnvironment.apiBaseUrl : "",
  cognitoHostedUiUrl: typeof publicEnvironment.cognitoHostedUiUrl === "string" ? publicEnvironment.cognitoHostedUiUrl : "",
  userPoolId: typeof publicEnvironment.userPoolId === "string" ? publicEnvironment.userPoolId : "",
  userPoolClientId: typeof publicEnvironment.userPoolClientId === "string" ? publicEnvironment.userPoolClientId : "",
  redirectUri: mesaCallbackUrl,
  logoutUri: mesaCallbackUrl,
  oauthScopes: ["openid", "email"]
});
