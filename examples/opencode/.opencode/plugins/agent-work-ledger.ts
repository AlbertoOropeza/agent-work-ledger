// TypeScript entry: same implementation, minimal local types (no deps).
// Agent Work Ledger OpenCode plugin (V1 hooks API; simulated, not
// live-validated). Fail-open: any ledger error allows the tool call,
// except an explicit guard block, which throws.
import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { existsSync, statSync } from "node:fs";

function callLedger(payload: any, directory?: string) {
  try {
    let validDir: string | undefined;
    try {
      validDir = typeof directory === "string" && existsSync(directory) && statSync(directory).isDirectory()
        ? directory : undefined;
    } catch { validDir = undefined; }
    const bin = process.env.LEDGER_BIN || "__LEDGER_BIN__";
    // Pin cwd to the project directory so the ledger binary writes to the correct project DB,
    // preventing accidental writes to a serve-cwd or unrelated project DB.
    const r = spawnSync(bin, ["hook", "--format", "opencode"], {
      input: JSON.stringify(payload), encoding: "utf8", timeout: 5000,
      cwd: validDir,
      env: (validDir && !process.env.AGENT_WORK_LEDGER_DB)
        ? { ...process.env, AGENT_WORK_LEDGER_DB: join(validDir, ".agent-work-ledger", "ledger.db") }
        : process.env,
    });
    if (r.status !== 0 || !r.stdout) return null;
    return JSON.parse(r.stdout.trim().split("\n").pop());
  } catch { return null; }
}

export const AgentWorkLedgerPlugin = async ({ directory }: { directory?: string }) => {
  const injected = new Set<string>();
  let resumeContext: string | null = null;
  return {
    event: async ({ event }: any) => {
      if (event?.type === "session.created") {
        const res = callLedger({ event: "session.created", directory,
          sessionID: event.properties?.info?.id || event.properties?.sessionID }, directory);
        resumeContext = res?.additionalContext || null;
      }
      if (event?.type === "session.idle" || event?.type === "session.deleted") {
        callLedger({ event: event.type, directory,
          sessionID: event.properties?.sessionID }, directory);
      }
    },
    "chat.message": async (input: any, output: any) => {
      // Best-effort resume injection once per session, if parts are mutable.
      try {
        const sid = input?.sessionID || "unknown";
        if (resumeContext && !injected.has(sid) && Array.isArray(output?.parts)) {
          const text = `\n[Agent Work Ledger resume]\n${resumeContext}`;
          if (output.parts.length > 0 && output.parts[0] && output.parts[0].text) {
            output.parts[0].text += text;
          }
          injected.add(sid);
        }
      } catch { /* documented limitation: use MCP ledger_resume */ }
      callLedger({ event: "chat.message", directory,
        sessionID: input?.sessionID,
        prompt: output?.parts?.map(p => p.text || "").join("\n") || "" }, directory);
    },
    "tool.execute.before": async (input: any, output: any) => {
      const res = callLedger({ event: "tool.execute.before", directory,
        sessionID: input?.sessionID, tool: input?.tool,
        args: output?.args || {} }, directory);
      if (res?.decision === "block") {
        throw new Error(res.reason || "Agent Work Ledger: duplicate experiment blocked");
      }
    },
    "tool.execute.after": async (input: any, output: any) => {
      callLedger({ event: "tool.execute.after", directory,
        sessionID: input?.sessionID, tool: input?.tool,
        args: input?.args || {},
        output: { output: output?.output || "", title: output?.title || "" } }, directory);
    },
    "shell.env": async (input: any, output: any) => {
      output.env = output.env || {};
      if (input?.sessionID) output.env.LEDGER_SESSION_ID = `opencode:${input.sessionID}`;
    },
  };
};
export default AgentWorkLedgerPlugin;
