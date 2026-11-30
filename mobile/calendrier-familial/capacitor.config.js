// L'URL du serveur est une CONFIGURATION (jamais un secret) : APP_URL (posée par build.sh), sinon le proxy de dev.
const url = process.env.APP_URL || "http://localhost:8400/app";
module.exports = {
  appId: "org.workplace.calendrierfamilial",
  appName: "Calendrier Familial",
  webDir: "www",
  server: { url, cleartext: url.startsWith("http://") },  // HTTP clair : dev seulement
  ios: { contentInset: "always" },
};
