"""Error types. Each has a one-line user_message for the UI."""


class VinylBarError(Exception):
    user_message = "Something went wrong"

    def __init__(self, message: str | None = None):
        super().__init__(message or self.user_message)
        if message:
            self.user_message = message


class NotLoggedIn(VinylBarError):
    user_message = 'Run "vinyl-bar login" in a terminal'


class NoConnection(VinylBarError):
    user_message = "No connection"


class RateLimited(VinylBarError):
    def __init__(self, retry_after: int = 0, message: str | None = None):
        self.retry_after = int(retry_after)
        super().__init__(message or f"Too many requests, try again in {self.retry_after} s")


class PremiumRequired(VinylBarError):
    user_message = "Spotify Premium is required"


class DeviceNotFound(VinylBarError):
    user_message = "Spotify player not found. Start it, or check device_name in the settings"


class PlayerNotRunning(VinylBarError):
    user_message = "Player is not running"


class Forbidden(VinylBarError):
    user_message = "Spotify does not allow this here"


class ApiError(VinylBarError):
    def __init__(self, status: int, reason: str = ""):
        self.status = int(status)
        self.reason = reason
        super().__init__(f"Spotify error {self.status}" + (f": {reason}" if reason else ""))
