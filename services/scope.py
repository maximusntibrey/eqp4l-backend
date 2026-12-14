"""Branch scoping for services (plan section 2, rule 6; CR2): who may see and act on which branch's records.

Super Admin and Warehouse Admin see every branch. Branch Admin sees their own branch; Front Staff the working
branch they chose today. A record outside the scope is 404 (never 403), the same as one that does not exist.
"""

from typing import Any

from accounts.models import User
from roles import constants as c
from roles.permissions import working_location_id
from roles.services import active_role

SEE_ALL = (c.SUPER_ADMIN, c.WAREHOUSE_ADMIN)


def sees_every_branch(user: User) -> bool:
    return active_role(user) in SEE_ALL


def scope_location_id(user: User, session: Any) -> int | None:
    """The one branch a Branch Admin or Front Staff works in, or None (no branch chosen, or sees all)."""
    return None if sees_every_branch(user) else working_location_id(user, session)


def can_see_location(user: User, session: Any, location_id: int) -> bool:
    return sees_every_branch(user) or scope_location_id(user, session) == location_id
