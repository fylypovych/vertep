"""Facebook official upload adapter (Graph API video upload).

Uses ``FACEBOOK_ACCESS_TOKEN`` and a page id (env ``FACEBOOK_PAGE_ID`` or
``metadata["page_id"]``). Uploads a video to the page via the Graph API
``/{page-id}/videos`` multipart endpoint.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from publishers.base import Publisher, check_response, fetch_permalink, photo_publish_response
from publishers.oauth import FacebookTokenProvider

_GRAPH = "https://graph.facebook.com/v21.0"


class FacebookPublisher(Publisher):
    channel = "facebook"
    credential_env = "FACEBOOK_ACCESS_TOKEN"
    required_scopes = ["pages_manage_posts", "pages_manage_engagement"]

    def _probe_request(self, token: str):
        return (f"{_GRAPH}/{os.getenv('FACEBOOK_PAGE_ID')}",
                {"params": {"fields": "id", "access_token": token}})

    def _publish_live(self, video_path: str, metadata: dict) -> dict:
        token = FacebookTokenProvider().access_token()
        page_id = (
            os.getenv("FACEBOOK_PAGE_ID")
            or metadata.get("page_id")
            or metadata.get("facebook_page_id")
        )
        if not page_id:
            raise ValueError("FACEBOOK_PAGE_ID is required for Facebook publishing")
        description = metadata.get("description", "") or metadata.get("topic", "")
        form = {"access_token": token}
        if description:
            form["description"] = description
        files = None
        if os.path.isfile(video_path):
            files = {"file": ("video.mp4", open(video_path, "rb"))}

        response = self.transport.post(
            f"{_GRAPH}/{page_id}/videos", data=form, files=files
        )
        check_response(response)
        video_id = response.json().get("id")
        return {
            "channel": self.channel,
            "status": "PUBLISHED",
            "id": video_id,
            "url": (
                f"https://www.facebook.com/{page_id}/videos/{video_id}"
                if video_id
                else None
            ),
            "upload": {"mode": "graph-api-multipart"},
        }

    def publish_photo(self, photo_path: str, caption: str, *, page_id: str, task_token: str | None = None) -> dict:
        if not isinstance(page_id, str) or not re.fullmatch(r"[0-9]+", page_id):
            raise ValueError("A valid explicit Facebook Page ID is required")
        token = FacebookTokenProvider().access_token() if task_token is None else task_token
        if not token:
            raise ValueError("Facebook Page credentials are unavailable")
        path = Path(photo_path)
        mime_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(path.suffix.lower())
        if not mime_type:
            raise ValueError("Unsupported Facebook photo type")
        with path.open("rb") as stream:
            result = photo_publish_response(lambda: self.transport.post(
                f"{_GRAPH}/{page_id}/photos",
                data={"message": caption, "published": "true", "access_token": token},
                files={"source": ("photo" + path.suffix.lower(), stream, mime_type)},
            ))
        photo_id = result["id"]
        post = result.get("post_id")
        post_id = post if isinstance(post, str) and re.fullmatch(r"[0-9]+(?:_[0-9]+)?", post) else None
        link = fetch_permalink(self.transport, f"{_GRAPH}/{post_id or photo_id}", token, "permalink_url")
        return {"channel": self.channel, "status": "PUBLISHED", "id": post_id or photo_id,
                "remote_id": post_id or photo_id, "photo_id": photo_id, "url": link or "",
                "permalink_available": bool(link)}
