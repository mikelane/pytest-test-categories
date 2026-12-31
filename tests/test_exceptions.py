"""Unit tests for the messages of the hermeticity violation exceptions."""

from __future__ import annotations

import pytest

from pytest_test_categories.exceptions import NetworkAccessViolationError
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
