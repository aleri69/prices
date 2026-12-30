"""Single source of truth for release artifact naming and verification."""
VERSION = 18
SOURCE_ARCHIVE = f'AASoftIR-prices-v{VERSION}-Complete-Source.zip'
DASHBOARD = f'prices-v{VERSION}-offline-dashboard-example.html'
EXPECTED_OUTPUTS = frozenset({SOURCE_ARCHIVE, DASHBOARD})
TAG_PREFIX = f'prices-v{VERSION}-ci-'
