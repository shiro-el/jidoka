from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    USAGE = 2
    GATE = 3
    LINT = 4
    STORAGE = 5


EXIT_CODE_HELP = {
    ExitCode.OK: 'ok',
    ExitCode.USAGE: 'misuse or invalid input',
    ExitCode.GATE: 'MSA, zero-items, or data gate failure',
    ExitCode.LINT: 'schema or lint violation',
    ExitCode.STORAGE: 'storage or permission error',
}


class JidokaError(Exception):
    code = ExitCode.USAGE

    def __init__(self, message: str, result: dict | None = None):
        super().__init__(message)
        self.result = result


class UsageError(JidokaError):
    code = ExitCode.USAGE


class GateError(JidokaError):
    code = ExitCode.GATE


class LintError(JidokaError):
    code = ExitCode.LINT


class StorageError(JidokaError):
    code = ExitCode.STORAGE
