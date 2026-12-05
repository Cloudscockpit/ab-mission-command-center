// Entry point: a plain HTTP server on AWS_LAMBDA_HTTP_ENDPOINT (Interface I6).
import { createServer } from "node:http";
import { createApp, defaultDeps } from "./app.js";
import { loadConfig } from "./config.js";

const endpoint = process.env.AWS_LAMBDA_HTTP_ENDPOINT ?? "127.0.0.1:8080";
const idx = endpoint.lastIndexOf(":");
const host = idx > 0 ? endpoint.slice(0, idx).replace(/^\[|\]$/g, "") : "127.0.0.1";
const port = Number(idx > 0 ? endpoint.slice(idx + 1) : endpoint);

const server = createServer(createApp(defaultDeps(loadConfig())));
server.requestTimeout = 60_000;
server.headersTimeout = 15_000;
server.listen(port, host, () => {
  process.stdout.write(JSON.stringify({ msg: "listening", host, port }) + "\n");
});
