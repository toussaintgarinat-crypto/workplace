/* Snippet « signaler un problème » (S249b). Usage :
 * <script src="https://SUPPORT/signaler.js" data-app="mon-app" data-cle="CLE_PUBLIQUE"
 *         data-user="id-opaque" data-version="1.2.3" defer></script>
 * Tout le contenu est inséré via textContent (jamais d'HTML injecté) : aucune injection HTML possible.
 * Rien n'est envoyé sans case de consentement cochée. */
(function (global) {
  "use strict";
  var EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
  var JETON = /\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+\/=-]{8,}/gi;
  var CLE_VAL = /\b(password|passwd|pwd|token|secret|api[_-]?key|authorization)(["']?\s*[:=]\s*["']?)[^\s"',;&]+/gi;
  var IP = /\b(?:\d{1,3}\.){3}\d{1,3}\b/g;
  var SECRETS = /^(authorization|cookie|set-cookie|x-api-key|password|token|secret)$/i;

  function masquer(t) {
    return String(t == null ? "" : t).slice(0, 20000).replace(JETON, "[jeton]").replace(CLE_VAL, "$1$2[masque]")
      .replace(EMAIL, "[email]").replace(IP, "[ip]");
  }

  function masquerValeur(v, prof) {
    if (prof > 8) return "[profond]";
    if (typeof v === "string") return masquer(v);
    if (Array.isArray(v)) return v.map(function (x) { return masquerValeur(x, prof + 1); });
    if (v && typeof v === "object") {
      var o = {};
      Object.keys(v).forEach(function (k) {
        o[k] = SECRETS.test(k) ? "[masque]" : masquerValeur(v[k], prof + 1);
      });
      return o;
    }
    return v;
  }

  /* À brancher sur le SDK Sentry/GlitchTip : Sentry.init({ beforeSend: WorkplaceSupport.beforeSend }). */
  function beforeSend(event) {
    var e = masquerValeur(event, 0);
    if (e && e.user) { e.user = e.user.id ? { id: String(e.user.id) } : undefined; }
    if (e && e.request) { delete e.request.cookies; delete e.request.query_string; }
    return e;
  }

  var derniere = "";
  if (global.addEventListener) {
    global.addEventListener("error", function (ev) { derniere = masquer(ev && ev.message).slice(0, 300); });
    global.addEventListener("unhandledrejection", function (ev) {
      derniere = masquer(ev && ev.reason && (ev.reason.message || ev.reason)).slice(0, 300);
    });
  }

  function monter(script) {
    var doc = global.document;
    var api = script.getAttribute("data-api") || new URL(script.src).origin;
    var bouton = doc.createElement("button");
    bouton.type = "button"; bouton.textContent = "Signaler un problème";
    bouton.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483000";
    var boite = doc.createElement("form"); boite.hidden = true;
    boite.style.cssText = "position:fixed;right:16px;bottom:56px;z-index:2147483000;background:#fff;color:#000;" +
      "border:1px solid #888;padding:12px;max-width:320px;font:14px sans-serif";
    var zone = doc.createElement("textarea"); zone.maxLength = 2000; zone.rows = 4; zone.style.width = "100%";
    zone.setAttribute("aria-label", "Décris le problème");
    var case_ = doc.createElement("input"); case_.type = "checkbox";
    var etiquette = doc.createElement("label");
    etiquette.appendChild(case_);
    etiquette.appendChild(doc.createTextNode(
      " J'accepte d'envoyer ce message, l'adresse (sans paramètres) de la page, la version de l'application et la dernière erreur affichée."));
    var envoyer = doc.createElement("button"); envoyer.type = "submit"; envoyer.textContent = "Envoyer";
    var etat = doc.createElement("p"); etat.setAttribute("role", "status");
    [zone, etiquette, envoyer, etat].forEach(function (n) { boite.appendChild(n); });
    bouton.addEventListener("click", function () { boite.hidden = !boite.hidden; });
    boite.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (!case_.checked) { etat.textContent = "Coche la case de consentement pour envoyer."; return; }
      envoyer.disabled = true;
      global.fetch(api + "/signaler", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          app: script.getAttribute("data-app") || "", cle: script.getAttribute("data-cle") || "",
          consentement: true, commentaire: zone.value.slice(0, 2000),
          url: global.location.origin + global.location.pathname,
          erreur_recente: derniere, utilisateur: script.getAttribute("data-user") || "",
          version: script.getAttribute("data-version") || ""
        })
      }).then(function (r) {
        etat.textContent = r.ok ? "Merci, c'est envoyé." : "Envoi impossible (" + r.status + ").";
        if (r.ok) { zone.value = ""; case_.checked = false; }
      }).catch(function () { etat.textContent = "Envoi impossible."; })
        .then(function () { envoyer.disabled = false; });
    });
    var reponses = doc.createElement("div"); reponses.setAttribute("aria-live", "polite");
    boite.insertBefore(reponses, boite.firstChild);
    var u = script.getAttribute("data-user");
    if (u) {  /* réponses du support à tes signalements (texte seul, jamais de HTML) */
      global.fetch(api + "/reponses?app=" + encodeURIComponent(script.getAttribute("data-app") || "") +
        "&cle=" + encodeURIComponent(script.getAttribute("data-cle") || "") + "&utilisateur=" + encodeURIComponent(u))
        .then(function (r) { return r.ok ? r.json() : { reponses: [] }; })
        .then(function (d) {
          (d.reponses || []).forEach(function (x) {
            var p = doc.createElement("p"); p.textContent = "Réponse du support : " + String(x.texte);
            reponses.appendChild(p);
          });
          if ((d.reponses || []).length) bouton.textContent = "Signaler un problème (réponse reçue)";
        }).catch(function () {});
    }
    doc.body.appendChild(bouton); doc.body.appendChild(boite);
  }

  global.WorkplaceSupport = { beforeSend: beforeSend, masquer: masquer };
  if (typeof module !== "undefined" && module.exports) module.exports = global.WorkplaceSupport;
  var s = global.document && global.document.currentScript;
  if (s && s.getAttribute("data-app")) {
    if (global.document.readyState === "loading") global.document.addEventListener("DOMContentLoaded", function () { monter(s); });
    else monter(s);
  }
})(typeof window !== "undefined" ? window : globalThis);
