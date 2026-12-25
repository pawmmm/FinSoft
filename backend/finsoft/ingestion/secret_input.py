"""Local terminal entry with echo disabled throughout a complete PEM paste."""
import os
import sys
import termios

from .domain import IngestionError

LIMIT = 8192
FOOTERS = ('-----END EC PRIVATE KEY-----', '-----END PRIVATE KEY-----')


def read_hidden(prompt, *, multiline=False):
    # getpass toggles/flushes terminal state per call. A loop of getpass calls can
    # discard queued lines from one PEM paste. Hold echo off for the whole field.
    try:
        if not sys.stdin.isatty():
            raise OSError
        descriptor = os.dup(sys.stdin.fileno())
    except (OSError, ValueError):
        raise IngestionError('terminal_required', 'Open a local interactive terminal for credential setup.') from None
    with os.fdopen(descriptor, 'r', encoding='utf-8') as terminal:
        try:
            previous = termios.tcgetattr(descriptor)
            hidden = previous[:]
            hidden[3] &= ~(termios.ECHO | termios.ECHONL)
            termios.tcsetattr(descriptor, termios.TCSAFLUSH, hidden)
        except (OSError, termios.error):
            raise IngestionError('terminal_required', 'Hidden terminal entry is unavailable; no credential was read.') from None
        try:
            sys.stderr.write(prompt)
            sys.stderr.flush()
            lines, size = [], 0
            while True:
                line = terminal.readline(LIMIT + 1)
                if not line:
                    raise IngestionError('credentials_invalid', 'Credential entry ended before a complete field was received.')
                size += len(line)
                if size > LIMIT:
                    raise IngestionError('credentials_invalid', 'The credential field exceeded its size limit.')
                lines.append(line)
                if not multiline or not line.strip() or any(marker in line for marker in FOOTERS):
                    return ''.join(lines).rstrip('\r\n')
        finally:
            termios.tcsetattr(descriptor, termios.TCSAFLUSH, previous)
            sys.stderr.write('\n')
            sys.stderr.flush()
