"""Playwright configuration for Python E2E tests."""

import os
from playwright.sync_api import Playwright

# Base URL for tests - defaults to local development server
BASE_URL = os.getenv("PLAYWRIGHT_BASE_URL", "http://localhost:8080")

# Browser configuration
BROWSERS = ["chromium", "firefox", "webkit"]

# Test timeout
TEST_TIMEOUT = 30000

# Retry configuration
RETRIES = 2 if os.getenv("CI") else 0

# Workers configuration
WORKERS = 1 if os.getenv("CI") else "auto"


def pytest_configure(config):
    """Configure pytest with Playwright settings."""
    config.option.base_url = BASE_URL
    config.option.browser = BROWSERS
    config.option.headed = False
    config.option.slowmo = 0


def pytest_playwright_browser_context_args(browser_context_args, playwright: Playwright):
    """Configure browser context for Playwright tests."""
    return {
        **browser_context_args,
        "base_url": BASE_URL,
        "viewport": {"width": 1280, "height": 720},
        "ignore_https_errors": True,
        "record_video_dir": "test-results/videos" if os.getenv("CI") else None,
        "record_video_size": {"width": 1280, "height": 720},
    }


def pytest_playwright_browser_type_launch_args(browser_type_launch_args):
    """Configure browser launch arguments."""
    return {
        **browser_type_launch_args,
        "headless": not os.getenv("HEADED", "false").lower() == "true",
        "slow_mo": int(os.getenv("SLOWMO", "0")),
    }