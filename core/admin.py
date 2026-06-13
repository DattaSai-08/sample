from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import User, Course, Video, UserProgress, Enrollment

admin.site.register(User, UserAdmin)
admin.site.register(Course)
admin.site.register(Video)
admin.site.register(UserProgress)
admin.site.register(Enrollment)
