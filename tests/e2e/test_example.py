"""Example E2E test using Playwright with pytest."""

import pytest
from playwright.sync_api import Page, expect


def test_homepage_loads(page: Page):
    """Test that the homepage loads successfully."""
    page.goto("/")
    expect(page).to_have_title("Vertep")


def test_dashboard_accessible(page: Page):
    """Test that the dashboard is accessible."""
    page.goto("/dashboard")
    expect(page.locator("h1")).to_contain_text("Dashboard")


def test_login_page_loads(page: Page):
    """Test that the login page loads."""
    page.goto("/login")
    expect(page.locator("form")).to_be_visible()
    expect(page.locator('input[name="username"]')).to_be_visible()
    expect(page.locator('input[name="password"]')).to_be_visible()


@pytest.mark.parametrize("path", ["/jobs", "/workers", "/characters", "/workflows"])
def test_navigation_pages_load(page: Page, path: str):
    """Test that main navigation pages load."""
    page.goto(path)
    expect(page).not_to_have_title("404")