/* Public deployment configuration only. Never place secrets or private API keys here. */
window.MESA_CONFIG = Object.freeze({
  apiBaseUrl: "",
  cognitoHostedUiUrl: "",
  userPoolId: "",
  userPoolClientId: "",
  redirectUri: "",
  logoutUri: "",
  oauthScopes: ["openid", "email"]
});

/*
 * Set the API base URL to the deployed API Gateway stage URL (ending in /v1).
 * Set Cognito Hosted UI domain, app client ID, and exact callback/logout URLs.
 * The browser uses Authorization Code + PKCE. ID/access/refresh tokens are kept
 * in memory only; a page reload requires a fresh Hosted UI sign-in.
 * Merchant roles are never selected by the interface.
 */
