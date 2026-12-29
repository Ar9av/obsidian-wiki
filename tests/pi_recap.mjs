import assert from "node:assert/strict";

const { default: wikiRecap } = await import(process.argv[2]);
for (const key of Object.keys(process.env)) {
  if (key.startsWith("WIKI_RECAP_") || key === "WIKI_SESSION_RECAP") delete process.env[key];
}
const handlers = {};
const calls = [];
let result = { code: 0, stdout: "# Vault memory\nTest thread" };
wikiRecap({
  on(event, handler) { handlers[event] = handler; },
  async exec(command, args, options) {
    if (command === "git") return { code: 0, stdout: "/repo/demo\n" };
    calls.push({ command, args, options });
    if (result instanceof Error) throw result;
    return result;
  },
});

const ctx = { cwd: "/repo/demo/subdir" };
const event = { messages: [{ role: "user", content: "Hello" }] };
await handlers.session_start({}, ctx);
for (let i = 0; i < 2; i++) {
  const { messages } = await handlers.context(event);
  assert.equal(messages.length, 2);
  assert.match(messages[0].content, /Test thread/);
  assert.deepEqual(messages.slice(1), event.messages);
}
assert.equal(calls.length, 1);
assert.equal(calls[0].command, "obsidian-wiki");
assert.deepEqual(calls[0].args.slice(0, 2), ["memory", "recap"]);
assert.ok(calls[0].args.includes("--project=demo"));
assert.equal(calls[0].options.cwd, ctx.cwd);
assert.equal(calls[0].options.timeout, 10000);

for (result of [new Error("missing"), { code: 1 }, { code: 0, stdout: "*No vault memory recorded yet.*" }]) {
  await handlers.session_start({}, ctx);
  assert.equal(await handlers.context(event), undefined);
}
process.env.WIKI_SESSION_RECAP = "off";
const count = calls.length;
await handlers.session_start({}, ctx);
assert.equal(await handlers.context(event), undefined);
assert.equal(calls.length, count);
