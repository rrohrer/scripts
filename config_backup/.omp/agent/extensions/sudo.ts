/** OMP sends commands, never credentials. Tern owns the prompt's separate PTY. */
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../tern-auth");
const bin = join(root, "bin");
const askpass = join(root, "askpass");
const defaultTimeout = 120;

function error(text: string) {
  return { content: [{ type: "text" as const, text }], isError: true };
}

function quote(arg: string) {
  return "'" + arg.replaceAll("'", "'\\''") + "'";
}

export default function sudoExtension(pi: ExtensionAPI) {
  const z = pi.zod;
  // OMP refreshes the shell environment after session_start. Its noninteractive
  // overlay forces SSH_ASKPASS=false per call, so bin/ssh restores it at exec.
  pi.on("session_start", () => {
    if (!process.env.TERN_PANE || !process.env.TERN_EXE) return;
    const paths = process.env.PATH?.split(":") ?? [];
    if (!paths.includes(bin)) process.env.PATH = [bin, ...paths].join(":");
    Object.assign(process.env, {
      SUDO_ASKPASS: askpass, SSH_ASKPASS: askpass, SSH_ASKPASS_REQUIRE: "force", GIT_ASKPASS: askpass,
    });
  });

  for (const elevated of [true, false]) {
    const host = z.string().describe("OpenSSH alias or [user@]host. Use SSH config for keys and jump hosts.");
    pi.registerTool({
      name: elevated ? "run_as_sudo" : "run_over_ssh",
      label: elevated ? "Run as sudo" : "Run over SSH",
      description: (elevated
        ? "Run as root locally, or on an SSH host with host set. The human authorizes the command in Tern."
        : "Run an unprivileged command on an SSH host. For root commands use run_as_sudo with host.") +
        " SSH, sudo and Git credentials go through a private Tern prompt. Remote commands need Linux, /usr/bin/python3 (3.9+) and two SSH session channels. Never supply or request passwords in chat or arguments. Provide argv (preferred) or shellCommand. Returns stdout, stderr and exit code.",
      loadMode: "essential",
      approval: "exec",
      parameters: z.object({
        argv: z.array(z.string()).optional().describe("Program and literal arguments. Mutually exclusive with shellCommand."),
        shellCommand: z.string().optional().describe("Run with sh -c for pipelines or redirection, instead of argv."),
        host: elevated ? host.optional() : host,
        port: z.number().optional().describe("SSH port (defaults to SSH config)."),
        cwd: z.string().optional().describe("Working directory on the target. Defaults to session cwd locally or the SSH login directory remotely."),
        timeoutSec: z.number().optional().describe("Deadline including authentication, in seconds (default 120)."),
        reason: z.string().optional().describe("Short reason to show the user in Tern."),
      }),
      async execute(_id, params, signal, onUpdate, ctx) {
        const { argv, shellCommand, host, port, reason } = params;
        if (!!argv === (shellCommand != null) || (argv && !argv[0]) || (shellCommand != null && !shellCommand.trim())) {
          return error("Provide exactly one non-empty argv or shellCommand.");
        }
        if ((!elevated && !host) || (host != null && !/^(?:[\w.][\w.+-]*@)?[\w:][\w.:%-]*$/.test(host))) {
          return error("Specify an SSH alias or [user@]host, without options.");
        }
        if (port != null && (!host || !Number.isInteger(port) || port < 1 || port > 65535)) {
          return error("port requires a host and must be an integer from 1 to 65535.");
        }
        if (!process.env.TERN_PANE || !process.env.TERN_EXE) return error("Open OMP in a Tern session pane to use private authentication.");
        const timeoutSec = params.timeoutSec ?? defaultTimeout;
        if (!(timeoutSec > 0 && timeoutSec <= 2147483)) return error("Invalid command timeout.");
        const target = argv ?? ["sh", "-c", shellCommand!];
        if ([...target, params.cwd, reason].some(v => v?.includes("\0"))) return error("NUL is not allowed in command arguments.");
        const localCwd = ctx.cwd || pi.cwd;
        const cwd = params.cwd || (host ? undefined : localCwd);
        let command: string, args: string[];
        if (host) {
          // OpenSSH concatenates command arguments before the login shell parses them.
          const remote = elevated ? ["sudo", "--", ...target] : target;
          const line = (cwd ? `CDPATH= cd -- ${quote(cwd)} && ` : "") + "exec " + remote.map(quote).join(" ");
          command = join(bin, "ssh");
          args = ["-T", ...(port ? ["-p", String(port)] : []), "--", host, line];
        } else {
          command = join(bin, "sudo");
          args = ["--", ...target];
        }
        const start = Date.now();
        if (signal?.aborted) return error("Command cancelled.");
        onUpdate?.({ content: [{ type: "text", text: `Check Tern for authorization prompts${host ? ` for ${host}` : ""}.` }] });
        try {
          // pi.exec owns process-tree cancellation. The reason is per invocation,
          // not a mutable process-wide value shared by concurrent tool calls.
          const result = await pi.exec("/usr/bin/env", [`OMP_AUTH_REASON=${reason ?? ""}`, command, ...args], {
            cwd: host ? localCwd : cwd, signal, timeout: Math.ceil(timeoutSec * 1000),
          });
          const details = { argv, shellCommand, host, port, cwd, exitCode: result.code, durationMs: Date.now() - start };
          if (result.killed) {
            const outcome = signal?.aborted ? "cancelled" : `timed out after ${timeoutSec}s`;
            return { ...error(`Command ${outcome}.`), details: { ...details, outcome } };
          }
          const parts: string[] = [];
          if (result.stdout) parts.push(result.stdout.replace(/\n$/, ""));
          if (result.stderr) parts.push(`[stderr]\n${result.stderr.replace(/\n$/, "")}`);
          parts.push(`[exit ${result.code}]`);
          const denied = /authorization cancelled|no password was provided|permission denied \(.*(password|publickey)|host key verification failed/i;
          const outcome = result.code === 0 ? "ok" : denied.test(result.stderr) ? "auth_failed" : "nonzero_exit";
          return { content: [{ type: "text" as const, text: parts.join("\n") }], details: { ...details, outcome }, isError: result.code !== 0 };
        } catch (err) {
          return error(`Cannot launch ${host ? "SSH" : "sudo"}: ${String(err)}`);
        }
      },
    });
  }
}
