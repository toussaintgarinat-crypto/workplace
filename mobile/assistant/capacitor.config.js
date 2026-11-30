// L'URL du Cœur est une CONFIGURATION (jamais un secret) : APP_URL (posée par build.sh).
// Défaut = le Cœur local lancé par `docker run -p 5100:5000` (tableau de bord = assistant).
const url = process.env.APP_URL || "http://localhost:5100/dashboard";
module.exports = {
  appId: "org.workplace.assistant",
  appName: "Workplace",
  webDir: "www",
  server: { url, cleartext: url.startsWith("http://") },  // HTTP clair : dev seulement
  ios: { contentInset: "always" },
};
