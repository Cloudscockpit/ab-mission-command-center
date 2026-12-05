import { createServer } from "node:http";
import { DynamoDBClient } from "@aws-sdk/client-dynamodb";
import { KMSClient } from "@aws-sdk/client-kms";
import { createApp } from "./app.js";
import { loadConfig } from "./config.js";

const endpoint = process.env.AWS_LAMBDA_HTTP_ENDPOINT ?? "127.0.0.1:8080";
const sep = endpoint.lastIndexOf(":");
const host = endpoint.slice(0, sep).replace(/^\[|\]$/g, "");
const port = Number(endpoint.slice(sep + 1));

const app = createApp({
  config: loadConfig(),
  ddb: new DynamoDBClient({}),
  kms: new KMSClient({}),
  fetch: globalThis.fetch,
  now: () => Date.now(),
});

createServer(app).listen(port, host, () => {
  console.log(JSON.stringify({ event: "listening" }));
});
