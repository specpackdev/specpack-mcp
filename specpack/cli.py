#!/usr/bin/env python3
"""SpecPack console entry point."""
import json
import os
import shutil
import sys

from .mcp_server import main as serve_main
from .compile import main as compile_main


USAGE = (
    "specpack compile <spec.yaml|spec.json|https://...> -o <dir>   compile an OpenAPI spec\n"
    "specpack config <dir> [--name N]                  print an MCP client entry (absolute paths)\n"
    "specpack serve <dir>                              run the MCP server on stdio\n"
    "specpack --version                                print the installed version\n"
)


def client_command():
    """The most portable way to start this install, as (command, [args...]).

    Why not the bare name "specpack": GUI MCP clients do not inherit the shell
    PATH. Claude Desktop started from an icon, Cursor, and VS Code from a
    .desktop file spawn the server with a minimal environment, so a bare
    console-script name dies with ENOENT and the only trace is the client's own
    log — the user sees "the MCP server does not work" with nothing to fix.
    Measured on this box: the bare name resolves from a shell and fails under a
    GUI-like PATH.

    Order of preference, most faithful to what the user just ran:
      1. the console script that is executing right now (same install, absolute),
      2. `specpack` resolved on the user's PATH at config time,
      3. this very interpreter plus `-m specpack` (needs __main__.py).
    """
    argv0 = os.path.abspath(sys.argv[0]) if sys.argv[0] else ""
    if argv0 and os.path.isfile(argv0) and os.path.basename(argv0) in ("specpack", "specpack-mcp"):
        return argv0, []
    found = shutil.which("specpack")
    if found:
        return os.path.abspath(found), []
    return sys.executable, ["-m", "specpack"]


def config_main(argv):
    """Emit a ready-to-paste mcpServers entry.

    Exists because the obvious hand-written config is the one that breaks: MCP
    clients spawn the server with their own cwd, so "./mcp-github" resolves
    somewhere else and the server dies before the first request. Printing an
    absolute path makes the documented setup correct by construction.
    """
    args = list(argv)
    name = "specpack"
    if "--name" in args:
        i = args.index("--name")
        try:
            name = args[i + 1]
        except IndexError:
            print("specpack: --name needs a value", file=sys.stderr)
            return 2
        del args[i:i + 2]
    if len(args) != 1:
        print(USAGE, end="", file=sys.stderr)
        return 2
    index_dir = args[0]
    if os.path.isfile(index_dir):
        print(f"specpack: that is a file, not an index directory: "
              f"{os.path.abspath(index_dir)}", file=sys.stderr)
        print("  the index is a directory built by: specpack compile <spec> -o <dir>",
              file=sys.stderr)
        return 1
    if not os.path.isdir(index_dir):
        print(f"specpack: no such index directory: {os.path.abspath(index_dir)}", file=sys.stderr)
        print("  build one first: specpack compile <spec> -o <dir>", file=sys.stderr)
        return 1
    if not os.path.exists(os.path.join(index_dir, "manifest.json")):
        print(f"specpack: not a SpecPack index: {os.path.abspath(index_dir)} "
              "(manifest.json missing)", file=sys.stderr)
        return 1
    command, pre = client_command()
    entry = {
        "mcpServers": {
            name: {
                "command": command,
                "args": [*pre, "serve", os.path.abspath(index_dir)],
            }
        }
    }
    print(json.dumps(entry, indent=2))
    print(
        "\nPaste this into the client's MCP config. Both the command and the path\n"
        "are absolute on purpose:\n"
        "  - MCP clients run the server from their own working directory, so a\n"
        "    relative path would point at a directory that does not exist for them;\n"
        "  - a GUI client (Claude Desktop from an icon, Cursor, VS Code) does NOT\n"
        "    inherit your shell PATH, so a bare `specpack` would fail to spawn.\n"
        "Live calls stay disabled until SPECPACK_ALLOW_CALLS=1; credentials come\n"
        "from the environment, never from the conversation: SPECPACK_TOKEN for\n"
        "apiKey/bearer/oauth2, and SPECPACK_USER + SPECPACK_PASSWORD for http\n"
        "basic. The credential is placed where the operation's scheme says it\n"
        "belongs (header, query or cookie), not always in a header. When one\n"
        "operation requires several schemes TOGETHER (an API that wants a key\n"
        "AND a client id), each scheme reads its own variable: SPECPACK_<SCHEME>,\n"
        "upper-cased with runs of non-alphanumerics as '_' -- SPECPACK_APIKEY and\n"
        "SPECPACK_CLIENTID for schemes `apiKey` and `clientId`. One\n"
        "SPECPACK_TOKEN is never sent into two different slots.",
        file=sys.stderr,
    )
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(USAGE, end="", file=sys.stderr)
        return 2
    cmd = argv.pop(0)
    if cmd in ("-V", "--version", "version"):
        # Cycle 60: measured before this edit — `specpack --version` printed
        # "unknown command: --version" and exited 2. That is the first thing a
        # person types after `pip install .`, and the one command that tells
        # them which build they got. --help already worked; --version did not.
        from . import __version__
        print(f"specpack {__version__}")
        return 0
    if cmd == "compile":
        return compile_main(argv)
    if cmd in ("serve", "mcp"):
        return serve_main(argv)
    if cmd == "config":
        return config_main(argv)
    if cmd in ("-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
