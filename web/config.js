/* Public MESA endpoints. These identifiers and URLs are public client configuration, never secrets. */
const publicEnvironment = window.MESA_PUBLIC_CONFIG || {};
const mesaCallbackUrl = window.location.origin + window.location.pathname;
window.MESA_CONFIG = Object.freeze({
  apiBaseUrl: typeof publicEnvironment.apiBaseUrl === "string" ? publicEnvironment.apiBaseUrl : "https://pqau0ioe2g.execute-api.us-east-1.amazonaws.com/v1",
  cognitoHostedUiUrl: typeof publicEnvironment.cognitoHostedUiUrl === "string" ? publicEnvironment.cognitoHostedUiUrl : "https://mesa-participants-aptymok-2026.auth.us-east-1.amazoncognito.com",
  userPoolId: typeof publicEnvironment.userPoolId === "string" ? publicEnvironment.userPoolId : "us-east-1_JgaOfyz0k",
  userPoolClientId: typeof publicEnvironment.userPoolClientId === "string" ? publicEnvironment.userPoolClientId : "7ioilurn870bmh68bbiutnqn7j",
  redirectUri: mesaCallbackUrl,
  logoutUri: mesaCallbackUrl,
  oauthScopes: ["openid", "email"]
});
