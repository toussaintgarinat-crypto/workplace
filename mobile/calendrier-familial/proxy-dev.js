// Proxy de développement : le domaine de test (calendrier-test.s247.test) n'est pas résolvable depuis
// le simulateur ; on relaie localhost:8400 vers Traefik (VM 100) en imposant l'en-tête Host.
const http = require("http");
const CIBLE = process.env.CIBLE || "192.168.1.165", HOTE = process.env.HOTE || "calendrier-test.s247.test";
http.createServer((req, res) => {
  const p = http.request({ host: CIBLE, port: 80, path: req.url, method: req.method,
    headers: { ...req.headers, host: HOTE } }, (r) => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
  p.on("error", () => { res.writeHead(502); res.end("injoignable"); });
  req.pipe(p);
}).listen(8400, "127.0.0.1", () => console.log("proxy dev sur http://localhost:8400"));
