"""HTTP boundary: validation and response mapping; no provider or SQLite logic."""
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from .domain import IngestionError
from .service import ControlInput, JobInput, SourceInput


def install(app, service):
    router = APIRouter(prefix='/api/v1/ingestion')

    @app.exception_handler(IngestionError)
    async def ingestion_error(request, error):
        from fastapi.responses import JSONResponse
        return JSONResponse({'detail': error.message, 'code': error.code}, status_code=409)

    def guarded(operation):
        try:
            return operation()
        except KeyError:
            raise HTTPException(404, 'Source, job or record not found') from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.get('')
    def catalog():
        return service.catalog()

    @router.post('/sources', status_code=201)
    def add_source(value: SourceInput):
        return guarded(lambda: service.create_source(value))

    @router.get('/sources/{source_id}')
    def source(source_id: str):
        return guarded(lambda: service.source_detail(source_id))

    @router.post('/sources/{source_id}/jobs', status_code=202)
    def add_job(source_id: str, value: JobInput):
        return guarded(lambda: service.create_job(source_id, value))

    @router.post('/jobs/{job_id}/control')
    def control_job(job_id: str, value: ControlInput):
        return guarded(lambda: service.control(job_id, value))

    @router.get('/sources/{source_id}/records')
    def source_records(source_id: str, page: int = Query(1, ge=1), family: str | None = Query(None, max_length=80)):
        return guarded(lambda: service.records(source_id, page, family))

    @router.get('/records/{record_id}')
    def record(record_id: str):
        return guarded(lambda: service.record(record_id))

    @router.get('/payloads/{sha256}')
    def payload(sha256: str):
        value = guarded(lambda: service.payload(sha256))
        extension = 'csv' if value['content_type'] == 'text/csv' else ('json' if value['content_type'] == 'application/json' else 'bin')
        return Response(value['body'], media_type='application/octet-stream',
                        headers={'Content-Disposition': f'attachment; filename="{value["sha256"]}.{extension}"'})

    app.include_router(router)
