"""Portal Lambda (Function URL) via Mangum."""

from mangum import Mangum

from flagloop.portal.app import build_app

handler = Mangum(build_app(), lifespan="off")
