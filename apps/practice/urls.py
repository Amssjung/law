from django.urls import path

from apps.practice.api import (
    AnalogousView,
    EngagementView,
    FileMatterView,
    InterviewView,
    LockView,
    LoginView,
    MaterialView,
    MatterDetailView,
    MatterListView,
    ReviewDecisionView,
    ReviewListView,
    ReviewWithdrawView,
    SearchView,
    TaskListView,
    WorkbenchView,
)

urlpatterns = [
    path("auth/login/", LoginView.as_view(), name="api-login"),
    path("auth/lock/", LockView.as_view(), name="api-lock"),
    path("matters/", MatterListView.as_view(), name="api-matters"),
    path("matters/<int:matter_id>/", MatterDetailView.as_view(), name="api-matter"),
    path("matters/<int:matter_id>/interview/", InterviewView.as_view(), name="api-interview"),
    path("matters/<int:matter_id>/engagement/", EngagementView.as_view(), name="api-engagement"),
    path("matters/<int:matter_id>/file/", FileMatterView.as_view(), name="api-file"),
    path("matters/<int:matter_id>/analogous/", AnalogousView.as_view(), name="api-analogous"),
    path("reviews/", ReviewListView.as_view(), name="api-reviews"),
    path("reviews/<int:review_id>/decide/", ReviewDecisionView.as_view(), name="api-review-decide"),
    path("reviews/<int:review_id>/withdraw/", ReviewWithdrawView.as_view(), name="api-review-withdraw"),
    path("workbench/", WorkbenchView.as_view(), name="api-workbench"),
    path("search/", SearchView.as_view(), name="api-search"),
    path("tasks/", TaskListView.as_view(), name="api-tasks"),
    path("materials/<int:material_id>/", MaterialView.as_view(), name="api-material"),
]
