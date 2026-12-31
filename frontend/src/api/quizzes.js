import api from "./axios.js";

// Quizzes are written in the background by the local model (it takes minutes):
// createQuiz returns the job ("queued"); ask getQuiz until its status is "done" or "failed".

export async function createQuiz(courseId, request) {
  const res = await api.post(`/courses/${courseId}/quizzes`, request);
  return res.data.data.quiz;
}

export async function getQuiz(courseId, quizId) {
  const res = await api.get(`/courses/${courseId}/quizzes/${quizId}`);
  return res.data.data.quiz;
}

export async function listQuizzes(courseId) {
  const res = await api.get(`/courses/${courseId}/quizzes`);
  return res.data.data.quizzes;
}
