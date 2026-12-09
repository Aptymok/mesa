/* Public deployment configuration only. Never place secrets or private API keys here. */
const mesaCallbackUrl = window.location.origin + window.location.pathname;
window.MESA_CONFIG = Object.freeze({
  apiBaseUrl: "",
  cognitoHostedUiUrl: "",
  userPoolId: "",
  userPoolClientId: "",
  redirectUri: mesaCallbackUrl,
  logoutUri: mesaCallbackUrl,
  oauthScopes: ["openid", "email"]
});

/*
 * Set apiBaseUrl to the deployed API Gateway stage URL (ending in /v1).
 * Set cognitoHostedUiUrl, userPoolId and userPoolClientId from CDK outputs.
 * Cognito callback/logout URLs are derived from this page's exact origin and path.
 * The browser uses Authorization Code + PKCE. ID/access/refresh tokens are kept
 * in memory only; a page reload requires a fresh Hosted UI sign-in.
 * Merchant roles are never invented or granted by the interface.
 */
