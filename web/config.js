/* Deployment-owned public configuration. Never put secrets or private API keys here. */
window.MESA_CONFIG = Object.freeze({
  apiBaseUrl: "",
  cognitoHostedUiUrl: "",
  userPoolId: "",
  userPoolClientId: ""
});

/*
 * Authentication bridge contract:
 * A future Cognito Hosted UI integration may provide
 * window.MESA_SESSION.getAccessToken() and window.MESA_SESSION.getActor().
 * The token must remain in memory; do not write it to localStorage.
 * No role can be selected by the interface.
 */