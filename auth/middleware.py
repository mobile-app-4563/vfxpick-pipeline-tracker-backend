import os
from functools import wraps

import jwt
from flask import request

from common.http import failure


def token_required(handler):
    @wraps(handler)
    def decorated(*args, **kwargs):
        token = None
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()

        if not token:
            return failure("Authentication token is missing", 401)

        try:
            payload = jwt.decode(token, os.getenv("SECRET_KEY"), algorithms=["HS256"])
            current_user_id = payload.get("user_id")
            if not current_user_id:
                return failure("Token is invalid", 401)
        except jwt.ExpiredSignatureError:
            return failure("Token has expired", 401)
        except jwt.InvalidTokenError:
            return failure("Token is invalid", 401)

        # A user removed or disabled in User Management loses access right
        # away instead of when their token expires. get_user is cached and the
        # cache is cleared whenever a user is updated.
        from common.db_utils import get_user

        user = get_user(current_user_id)
        if not user:
            return failure("This account no longer exists.", 401)
        if user.get("status") == "Disabled":
            return failure(
                "This account has been disabled. Please contact the administrator.", 401
            )

        return handler(current_user_id, *args, **kwargs)

    return decorated
