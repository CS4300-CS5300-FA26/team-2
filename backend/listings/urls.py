from django.urls import path

from . import api

urlpatterns = [
    path("feed/", api.feed),
    path("saved/", api.saved_jobs),
    path("<int:listing_id>/apply/", api.apply_check_view),
    path("<int:listing_id>/save/", api.save_bookmark),
    path("<int:listing_id>/remove/", api.remove_bookmark),
    path("<int:listing_id>/notes/", api.add_note),
    path("notes/<int:note_id>/", api.delete_note),
    # Sprint 3 (US4.5): set the status of a saved job
    path("<int:listing_id>/status/", api.set_status),
    # Sprint 3 (US3.4): Create report
    path("<int:listing_id>/report/", api.report_listing),
    # Sprint 4 (US4A): Get description
    path("<int:listing_id>/description/", api.get_description),
]
