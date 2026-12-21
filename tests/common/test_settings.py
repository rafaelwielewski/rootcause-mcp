from pathlib import Path

import pytest

from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import get_runtime_settings, load_app_config


def test_should_load_valid_yaml_and_interpolate_env_variables_when_present_or_defaulted(tmp_path: Path) -> None:
    # Given
    config_file = tmp_path / 'rootcause.yaml'
    config_file.write_text(
        """
version: 1
default_environment: staging
backends:
  main_lgtm:
    type: lgtm
    timeout_seconds: 6.5
    options:
      loki_url: ${TEST_LOKI_URL}
      grafana_url: ${TEST_GRAFANA_URL:-http://localhost:3000}
services:
  checkout-service:
    description: Checkout API
    tags: [payments, critical]
    backends:
      - backend: main_lgtm
        service_selector: checkout
""",
        encoding='utf-8',
    )
    env = {'TEST_LOKI_URL': 'http://loki.internal:3100'}

    # When
    config = load_app_config(config_file, env=env)

    # Then
    assert config.default_environment == 'staging'
    assert config.backends['main_lgtm'].options['loki_url'] == 'http://loki.internal:3100'
    assert config.backends['main_lgtm'].options['grafana_url'] == 'http://localhost:3000'
    assert config.services['checkout-service'].backends[0].service_selector == 'checkout'


def test_should_raise_configuration_error_when_required_env_var_is_missing(tmp_path: Path) -> None:
    # Given
    config_file = tmp_path / 'rootcause.yaml'
    config_file.write_text(
        """
backends:
  main_lgtm:
    type: lgtm
    options:
      api_token: ${MISSING_SECRET_TOKEN}
services:
  checkout:
    backends:
      - backend: main_lgtm
""",
        encoding='utf-8',
    )

    # When / Then
    with pytest.raises(ConfigurationError, match='MISSING_SECRET_TOKEN'):
        load_app_config(config_file, env={})


def test_should_raise_configuration_error_when_service_references_unknown_backend(tmp_path: Path) -> None:
    # Given
    config_file = tmp_path / 'rootcause.yaml'
    config_file.write_text(
        """
backends:
  main_lgtm:
    type: lgtm
services:
  checkout:
    backends:
      - backend: nonexistent_backend
""",
        encoding='utf-8',
    )

    # When / Then
    with pytest.raises(ConfigurationError, match='nonexistent_backend'):
        load_app_config(config_file, env={})


def test_should_raise_configuration_error_when_noise_filter_regex_is_invalid(tmp_path: Path) -> None:
    # Given
    config_file = tmp_path / 'rootcause.yaml'
    config_file.write_text(
        """
backends:
  main_lgtm:
    type: lgtm
services:
  checkout:
    backends:
      - backend: main_lgtm
noise_filter:
  drop_patterns:
    - '[unclosed-group'
""",
        encoding='utf-8',
    )

    # When / Then
    with pytest.raises(ConfigurationError, match='Invalid regular expression'):
        load_app_config(config_file, env={})


def test_should_raise_configuration_error_when_file_missing_or_malformed_yaml(tmp_path: Path) -> None:
    # Given
    missing_file = tmp_path / 'does_not_exist.yaml'
    broken_yaml = tmp_path / 'broken.yaml'
    broken_yaml.write_text('backends: [unterminated', encoding='utf-8')
    non_mapping_yaml = tmp_path / 'list.yaml'
    non_mapping_yaml.write_text('- item1\n- item2\n', encoding='utf-8')

    # When / Then
    with pytest.raises(ConfigurationError, match='was not found'):
        load_app_config(missing_file)
    with pytest.raises(ConfigurationError, match='Failed to parse YAML'):
        load_app_config(broken_yaml)
    with pytest.raises(ConfigurationError, match='top-level YAML mapping'):
        load_app_config(non_mapping_yaml)


def test_should_expose_claude_sonnet_5_5_as_default_eval_model() -> None:
    # Given
    get_runtime_settings.cache_clear()

    # When
    settings = get_runtime_settings()

    # Then
    assert settings.eval_model == 'claude-sonnet-5-5'


def test_should_load_gcp_sentry_example_config_with_environment_variables() -> None:
    # Given
    env = {
        'GCP_PROJECT_ID': 'example-prod-project',
        'SENTRY_ORG': 'example-org',
        'SENTRY_AUTH_TOKEN': 'sntrys_example_token',
    }

    # When
    cfg = load_app_config(Path('config.gcp-sentry.example.yaml'), env=env)

    # Then
    assert set(cfg.backends.keys()) == {'gcp_prod', 'sentry_prod'}
    assert cfg.backends['gcp_prod'].options['project_id'] == 'example-prod-project'
    assert cfg.backends['sentry_prod'].options['organization'] == 'example-org'
    assert 'core-api' in cfg.services
    assert len(cfg.services['core-api'].backends) == 2


def test_should_load_aws_example_config_with_default_region() -> None:
    # Given / When
    cfg = load_app_config(Path('config.aws.example.yaml'), env={})

    # Then
    assert set(cfg.backends.keys()) == {'aws_full', 'aws_logs_only'}
    assert cfg.backends['aws_full'].options['region'] == 'us-east-1'
    assert cfg.backends['aws_logs_only'].options['enable_alerts'] is False
    assert 'payments-gateway' in cfg.services
    assert 'settlement-worker' in cfg.services


def test_should_load_remote_oauth_example_config_with_environment_variables() -> None:
    # Given
    env = {
        'OAUTH_ISSUER_URL': 'https://idp.example.com',
        'OAUTH_INTROSPECTION_URL': 'https://idp.example.com/oauth2/introspect',
        'OAUTH_CLIENT_ID': 'rootcause-rs',
        'OAUTH_CLIENT_SECRET': 'super-secret',
    }

    # When
    cfg = load_app_config(Path('config.remote-oauth.example.yaml'), env=env)

    # Then
    assert cfg.auth.mode == 'oauth_introspection'
    assert cfg.auth.issuer_url == 'https://idp.example.com'
    assert cfg.auth.required_scopes == ['rootcause:read']
    assert cfg.auth.validate_token_resource is True
    assert cfg.auth.allowed_hosts == ['rootcause.example.com']
