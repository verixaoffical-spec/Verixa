// T-058: the two small programs around a sandboxed test run (backend/sandbox.py). No dependencies.
//   node sandbox.js proxy <socket or port> <staging host:port> [other host[:port] ...]   on the server, outside the container
//   node sandbox.js relay <socket> <program> [args ...]                                  inside the container
// The container has no network. Its browser talks to 127.0.0.1:3128 (relay), which hands every connection to the proxy
// through a mounted socket, and the proxy only connects to the addresses it was started with.
const http = require('http'), net = require('net'), dns = require('dns');
const [mode, where, ...rest] = process.argv.slice(2);

if (mode === 'relay') {
  net.createServer(c => {
    const up = net.connect(where);
    c.pipe(up).pipe(c);
    c.on('error', () => up.destroy()); up.on('error', () => c.destroy());
  }).listen(3128, '127.0.0.1', () => {
    require('child_process').spawn(rest[0], rest.slice(1), { stdio: 'inherit' })
      .on('error', e => { console.error(String(e)); process.exit(127); })
      .on('exit', code => process.exit(code ?? 1));
  });
} else if (mode === 'proxy') {
  // Never, not even for staging: "this machine's cloud account" addresses. For the other hosts also every private network
  const never = new net.BlockList(), inside = new net.BlockList();
  for (const list of [never, inside]) {
    list.addSubnet('169.254.0.0', 16); list.addSubnet('0.0.0.0', 8);
    list.addSubnet('fe80::', 10, 'ipv6'); list.addAddress('fd00:ec2::254', 'ipv6'); list.addAddress('::', 'ipv6');
  }
  for (const [ip, bits] of [['10.0.0.0', 8], ['127.0.0.0', 8], ['172.16.0.0', 12], ['192.168.0.0', 16], ['100.64.0.0', 10]]) inside.addSubnet(ip, bits);
  inside.addSubnet('fc00::', 7, 'ipv6'); inside.addAddress('::1', 'ipv6');

  const [staging, ...others] = rest.map(a => a.toLowerCase());
  const list = host => {  // the block list for an allowed address, or null when it is not allowed
    if (host === staging) return never;
    return others.includes(host) || others.some(o => host === o + ':80' || host === o + ':443') ? inside : null;
  };
  // The name is looked up here and the answer checked, so a name that points inside is refused as well
  const checked = blocked => (host, options, done) => dns.lookup(host, { ...options, all: true }, (err, found) => {
    if (err) return done(err);
    const good = found.filter(a => !blocked.check(a.address, a.family === 6 ? 'ipv6' : 'ipv4'));
    if (!good.length) return done(new Error('address not allowed'));
    return options.all ? done(null, good) : done(null, good[0].address, good[0].family);
  });
  const target = (hostname, port) => {
    const host = hostname.replace(/^\[|\]$/g, '').toLowerCase(), blocked = list(`${hostname.toLowerCase()}:${port}`);
    if (!blocked || (net.isIP(host) && blocked.check(host, net.isIP(host) === 6 ? 'ipv6' : 'ipv4'))) return null;
    return { host, port: Number(port), lookup: checked(blocked) };
  };
  const refusal = host => `Verixa: tests may only open the staging site, not ${host}`;

  const server = http.createServer((req, res) => {
    let url;
    try { url = new URL(req.url); } catch { res.writeHead(400).end(); return; }
    const to = url.protocol === 'http:' && target(url.hostname, url.port || 80);
    if (!to) { res.writeHead(403, { 'content-type': 'text/plain' }).end(refusal(url.host)); return; }
    const headers = { ...req.headers, host: url.host };
    delete headers['proxy-connection'];
    const up = http.request({ ...to, method: req.method, path: url.pathname + url.search, headers }, r => {
      res.writeHead(r.statusCode, r.statusMessage, r.rawHeaders);
      r.pipe(res);
      r.on('error', () => res.destroy());
    });
    up.on('error', e => (res.headersSent ? res.destroy() : res.writeHead(502).end(String(e.message))));
    res.on('close', () => up.destroy());
    req.pipe(up);
  });
  server.on('connect', (req, client, head) => {  // https and web sockets
    const at = req.url.lastIndexOf(':'), to = target(req.url.slice(0, at), req.url.slice(at + 1));
    client.on('error', () => {});
    if (!to) { client.end(`HTTP/1.1 403 Forbidden\r\n\r\n${refusal(req.url)}`); return; }
    const up = net.connect(to, () => {
      client.write('HTTP/1.1 200 Connection established\r\n\r\n');
      up.write(head);
      up.pipe(client).pipe(up);
    });
    up.on('error', () => client.destroy()); client.on('close', () => up.destroy());
  });
  server.on('clientError', (_e, socket) => socket.destroy());
  server.requestTimeout = 0;
  server.listen(/^\d+$/.test(where) ? { port: Number(where), host: '127.0.0.1' } : where, () => console.log('ready'));
}
