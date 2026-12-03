from django.urls import path

from operations import accounts, views_admin as admin, views_driver as driver

urlpatterns = [
    path("", accounts.home, name="home"),
    path("login/", accounts.sign_in, name="login"),
    path("logout/", accounts.sign_out, name="logout"),
    path("operations/", admin.dashboard, name="dashboard"),
    path("operations/assign/", admin.assign, name="assign"),
    path("operations/routes/<int:pk>/", admin.route_detail, name="route-detail"),
    path("operations/routes/<int:pk>/edit/", admin.edit_route, name="edit-route"),
    path("operations/routes/<int:pk>/reassign/", admin.reassign, name="reassign"),
    path("operations/routes/<int:pk>/reopen/", admin.reopen, name="reopen"),
    path("operations/accounts/", admin.accounts, name="accounts"),
    path("operations/accounts/new/", admin.account_edit, name="account-new"),
    path("operations/accounts/<int:pk>/", admin.account_edit, name="account-edit"),
    path("operations/vans/", admin.vans, name="vans"),
    path("operations/vans/new/", admin.van_edit, name="van-new"),
    path("operations/vans/<int:pk>/", admin.van_edit, name="van-edit"),
    path("operations/audit/", admin.audit_log, name="audit"),
    path("operations/evidence/<uuid:uid>/", admin.photo_view, name="photo-view"),
    path("driver/", driver.driver, name="driver"),
    path("driver/shell/", driver.driver_shell, name="driver-shell"),
    path("driver/sw.js", driver.worker, name="driver-worker"),
    path("api/driver/day/", driver.day, name="driver-day"),
    path("api/driver/uploads/", driver.register, name="driver-register"),
    path("api/driver/uploads/<uuid:uid>/", driver.upload, name="driver-upload"),
    path("api/driver/routes/<int:pk>/submit/", driver.submit, name="driver-submit"),
]
