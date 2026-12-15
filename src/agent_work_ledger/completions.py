"""Shell completion scripts generated from the live argparse parser.

Generating from the parser (instead of a hand-maintained list) means a
new subcommand or option appears in completions automatically and can
never drift from the real CLI.
"""
from __future__ import annotations

import argparse

SHELLS = ("bash", "zsh", "powershell")


def _command_options(parser: argparse.ArgumentParser) -> dict[str, list[str]]:
    """Map subcommand name -> its long/short option strings."""
    commands: dict[str, list[str]] = {}
    for action in parser._actions:  # argparse has no public introspection
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                options: list[str] = []
                for sub_action in sub._actions:
                    options.extend(sub_action.option_strings)
                commands[name] = sorted(set(options))
    return commands


def _global_options(parser: argparse.ArgumentParser) -> list[str]:
    options: list[str] = []
    for action in parser._actions:
        options.extend(action.option_strings)
    return sorted(set(options))


def completion_script(shell: str, parser: argparse.ArgumentParser) -> str:
    shell = (shell or "").strip().lower()
    if shell not in SHELLS:
        raise ValueError(
            f"unknown shell {shell!r}; use one of {', '.join(SHELLS)} "
            f"(hint: ledger completion bash >> ~/.bashrc)")
    commands = _command_options(parser)
    names = sorted(commands)
    global_opts = _global_options(parser)
    if shell == "bash":
        return _bash(names, commands, global_opts)
    if shell == "zsh":
        return _zsh(names, commands, global_opts)
    return _powershell(names, commands, global_opts)


def _bash(names, commands, global_opts) -> str:
    cases = "\n".join(
        f'        {name}) opts="{" ".join(commands[name])}" ;;'
        for name in names)
    return f"""# Agent Work Ledger bash completion.
# Install: ledger completion bash >> ~/.bashrc   (then restart the shell)
_ledger_complete() {{
    local cur prev opts
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    if [ "$COMP_CWORD" -eq 1 ]; then
        COMPREPLY=( $(compgen -W "{" ".join(names)} {' '.join(global_opts)}" -- "$cur") )
        return 0
    fi
    case "${{COMP_WORDS[1]}}" in
{cases}
        *) opts="{' '.join(global_opts)}" ;;
    esac
    COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
    return 0
}}
complete -F _ledger_complete ledger
"""


def _zsh(names, commands, global_opts) -> str:
    cases = "\n".join(
        f'        {name}) opts=({" ".join(commands[name])}) ;;'
        for name in names)
    return f"""#compdef ledger
# Agent Work Ledger zsh completion.
# Install: ledger completion zsh > "${{fpath[1]}}/_ledger"   (then restart zsh)
_ledger() {{
    local -a commands opts
    commands=({" ".join(names)})
    if (( CURRENT == 2 )); then
        compadd -- $commands {' '.join(global_opts)}
        return
    fi
    case "${{words[2]}}" in
{cases}
        *) opts=({' '.join(global_opts)}) ;;
    esac
    compadd -- $opts
}}
_ledger "$@"
"""


def _powershell(names, commands, global_opts) -> str:
    entries = ",\n        ".join(
        f"'{name}' = @({', '.join(repr(o) for o in commands[name])})"
        for name in names)
    all_names = ", ".join(repr(n) for n in names)
    all_global = ", ".join(repr(o) for o in global_opts)
    return f"""# Agent Work Ledger PowerShell completion.
# Install: ledger completion powershell >> $PROFILE   (then restart PowerShell)
Register-ArgumentCompleter -CommandName ledger -ScriptBlock {{
    param($wordToComplete, $commandAst, $cursorPosition)
    $commands = @({all_names})
    $globalOptions = @({all_global})
    $optionsByCommand = @{{
        {entries}
    }}
    $words = $commandAst.ToString() -split '\\s+'
    if ($words.Count -le 2) {{
        $candidates = $commands + $globalOptions
    }} elseif ($optionsByCommand.ContainsKey($words[1])) {{
        $candidates = $optionsByCommand[$words[1]]
    }} else {{
        $candidates = $globalOptions
    }}
    $candidates |
        Where-Object {{ $_ -like "$wordToComplete*" }} |
        ForEach-Object {{
            [System.Management.Automation.CompletionResult]::new(
                $_, $_, 'ParameterValue', $_)
        }}
}}
"""
