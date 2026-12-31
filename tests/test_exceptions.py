"""Unit tests for the messages of the hermeticity violation exceptions."""

from __future__ import annotations

import pytest

from pytest_test_categories.exceptions import (
    NetworkAccessViolationError,
    SubprocessViolationError,
)
from pytest_test_categories.types import TestSize


@pytest.mark.small
class DescribeNetworkAccessViolationRemediation:
    @pytest.mark.parametrize('lookup_function', ['gethostbyname', 'getaddrinfo'])
    def it_advises_mocking_the_lookup_function_first(self, lookup_function: str) -> None:
        error = NetworkAccessViolationError(TestSize.SMALL, 'test_x.py::it_x', 'example.com', 0, lookup_function)

        assert error.remediation[0] == f'Mock socket.{lookup_function} using pytest-mock (mocker.patch)'

    def it_does_not_assume_a_lookup_is_http(self) -> None:
        error = NetworkAccessViolationError(TestSize.SMALL, 'test_x.py::it_x', 'example.com', 0, 'gethostbyname')

        assert 'HTTP' not in str(error.remediation)

    def it_keeps_the_http_advice_for_a_connection(self) -> None:
        error = NetworkAccessViolationError(TestSize.SMALL, 'test_x.py::it_x', 'example.com', 443)

        assert error.remediation == [
            'Mock the network call using responses, httpretty, or respx',
            'Use dependency injection to provide a fake HTTP client',
            'Change test category to @pytest.mark.medium (if network access is required)',
        ]


def _worker_violation() -> SubprocessViolationError:
    return SubprocessViolationError(TestSize.SMALL, 'test_x.py::it_x', '_process_worker', (), 'multiprocessing.Process')


@pytest.mark.small
class DescribeMultiprocessingViolationMessage:
    def it_does_not_claim_the_worker_has_no_arguments(self) -> None:
        assert _worker_violation().what_happened == 'Attempted multiprocessing.Process: _process_worker'

    def it_advises_mocking_whatever_starts_the_process(self) -> None:
        assert _worker_violation().remediation[0] == (
            'Mock the pool, executor or manager that starts the process, or multiprocessing.Process, '
            'using pytest-mock (mocker.patch)'
        )

    def it_still_says_that_a_command_has_no_arguments(self) -> None:
        error = SubprocessViolationError(TestSize.SMALL, 'test_x.py::it_x', 'ls', (), 'subprocess.run')

        assert error.what_happened == 'Attempted subprocess.run: ls (no args)'
