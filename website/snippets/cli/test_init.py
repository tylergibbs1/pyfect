from typing import Never

import pyfect as fx
from pyfect import console, layer, platform, testing
from pyfect.cli import Config, Flag, ShowHelp, command, prompt
from pyfect.cli.terminal_capabilities import Capabilities, TerminalCapabilities
from pyfect.terminal import Terminal


class Init(Config):
    # Asked for when the flag is missing and the terminal can prompt.
    name = Flag.string("name").with_fallback_prompt(prompt.string("Project name"))


@fx.fn
def init(config: Init):
    template = yield from prompt.select(
        [prompt.Choice("Library", "lib"), prompt.Choice("Application", "app")],
        message="Template",
    )
    if (yield from prompt.confirm("Create it?", initial=True)):
        yield from console.log(f"created {config.name} from the {template} template")


cli = command.run_with(command.make("init", Init, init), version="1.0.0")


# A TestTerminal reads the key presses a test scripts and records what is displayed.
prompts = Capabilities(can_color=False, can_animate=False, can_prompt=True)
terminal = layer.merge(testing.TestTerminal.layer(), layer.succeed(TerminalCapabilities, prompts))


def run(args: list[str], script: fx.Effect[None, Never, Terminal] = fx.void):
    """Queues the user's key presses, runs the command, and gives what was displayed."""
    session = script.and_then(cli(args)).and_then(testing.terminal_output)
    return session.pipe(fx.provide(terminal)).pipe(fx.provide(platform.layer))


@testing.effect
def test_prompts_for_what_the_flags_left_out():
    @fx.gen
    def user():
        yield from testing.input_text("demo\r")
        yield from testing.input_key("down")
        yield from testing.input_text("\r\r")

    shown = yield from run([], user)
    assert "Project name" in "".join(shown)
    assert (yield from testing.log_lines) == ["created demo from the app template"]


@testing.effect
def test_a_flag_skips_its_prompt():
    yield from run(["--name", "demo"], testing.input_text("\rn"))
    assert (yield from testing.log_lines) == []


@testing.effect
def test_a_typo_suggests_the_flag():
    error = yield from run(["--nmae", "demo"]).flip()
    assert isinstance(error, ShowHelp)
    printed = "\n".join(map(str, (yield from testing.error_lines)))
    assert "Did you mean this?\n    --name" in printed
