from __future__ import annotations

import threading

from .brand_profile import BrandProfile
from .endpoints import endpoint_candidates
from .logging_utils import log_error
from .ui_common import should_fetch_remote_content
from .ui_palette import display_text


class ContentServices:
    def start_background_services_if_allowed(self) -> None:
        if (
            not self._background_services_enabled
            or self._background_threads_started
            or not self.config.get("onboarding", {}).get("completed", False)
        ):
            return
        self._background_threads_started = True
        self._start_brand_profile_loop()
        self._start_feed_loop()
        if getattr(self, "_package_update_status", "") == "packaged":
            self.root.after(5000, self._check_store)
        else:
            self._start_update_loop()

    def _wait_for_service_refresh(self, hours_key: str, default_hours: int, *, seconds: int | None = None) -> bool:
        seconds = max(1, int(self.config.get(hours_key, default_hours))) * 3600 if seconds is None else seconds
        self._service_wakeup.wait(seconds)
        self._service_wakeup.clear()
        return self._closing

    def _start_feed_loop(self) -> None:
        def worker() -> None:
            while not self._closing:
                if should_fetch_remote_content(self.config):
                    generation = self._remote_content_generation
                    result = self._fetch_feed_with_fallback()
                    if not self._closing and should_fetch_remote_content(self.config):
                        try:
                            self.root.after(0, lambda result=result, generation=generation: self._apply_feed_result(result, generation=generation))
                        except Exception:
                            return
                if self._wait_for_service_refresh("feed_refresh_hours", 6):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _start_brand_profile_loop(self) -> None:
        def worker() -> None:
            while not self._closing:
                if should_fetch_remote_content(self.config):
                    generation = self._remote_content_generation
                    profile = self._fetch_brand_profile_with_fallback()
                    if profile and not self._closing and should_fetch_remote_content(self.config):
                        try:
                            self.root.after(0, lambda profile=profile, generation=generation: self._apply_brand_profile(profile, generation=generation))
                        except Exception:
                            return
                if self._wait_for_service_refresh("feed_refresh_hours", 6):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _remote_result_is_current(self, generation: int | None) -> bool:
        return (
            not getattr(self, "_closing", False)
            and should_fetch_remote_content(self.config)
            and (generation is None or generation == getattr(self, "_remote_content_generation", 0))
        )

    def _apply_brand_profile(self, profile: BrandProfile, *, generation: int | None = None) -> None:
        if not self._remote_result_is_current(generation):
            return
        try:
            self.brand_manager.save(profile.data)
        except OSError as exc:
            log_error("Nie udało się zapisać zdalnego profilu marki", exc)
            return
        self.brand = profile
        self.root.title(display_text(self.brand.app_name))

    def _apply_feed_result(self, result, *, generation: int | None = None) -> None:
        if result.error and not (result.quotes or result.materials or result.high_priority):
            log_error("Feed niedostępny. Aplikacja zostaje przy lokalnych albo ostatnich poprawnych materiałach.", result.error)
            return
        if not self._remote_result_is_current(generation):
            return
        self.quote_repo.set_remote_quotes(result.quotes)
        self.remote_materials = result.materials
        self.high_priority_messages = result.high_priority
        if result.error:
            log_error("Feed zwrócił błąd, ale część materiałów została zachowana.", result.error)

    def _fetch_feed_with_fallback(self):
        last_result = None
        allowed_domains = self.config["content"]["allowed_domains"]
        for url in endpoint_candidates(
            self.config, "remote_feed_url", allowed_domains, self.brand.app_version
        ):
            result = self.feed_client.fetch(url)
            last_result = result
            if not result.error:
                return result
        return last_result or self.feed_client.fetch("")

    def _fetch_brand_profile_with_fallback(self) -> BrandProfile | None:
        allowed_domains = self.config["content"]["allowed_domains"]
        for url in endpoint_candidates(
            self.config, "brand_profile_url", allowed_domains, self.brand.app_version
        ):
            profile = self.brand_manager.fetch_remote(url, allowed_domains, persist=False)
            if profile is not None:
                return profile
        return None
