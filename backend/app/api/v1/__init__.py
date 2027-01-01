from fastapi import APIRouter
from app.api.v1 import auth, users, courses, teaching_assistants, resources, quizzes, announcements, ta_questions, deadlines

router = APIRouter()
router.include_router(auth.router, tags=["authentication"])
router.include_router(users.router, tags=["users"])
router.include_router(courses.router)
router.include_router(teaching_assistants.router)
router.include_router(resources.router)
router.include_router(quizzes.router)
router.include_router(announcements.router)
router.include_router(ta_questions.router)
router.include_router(deadlines.router)
