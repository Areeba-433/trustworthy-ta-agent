import api from "./axios.js";

export async function getTaForCourse(courseId) {
  const res = await api.get(`/courses/${courseId}/ta`);
  return res.data.data.ta;
}

export async function updateTaForCourse(courseId, payload) {
  const res = await api.put(`/courses/${courseId}/ta`, payload);
  return res.data.data.ta;
}

// Ask the course's teaching assistant a question. Answered only from the course's
// material; returns { answer, answered, sources: [{ chunk_id, cite, title, heading, text }] }.
// history is the recent conversation as [{ role: "user"|"assistant", content }], oldest first.
export async function askTa(courseId, question, history = []) {
  const res = await api.post(`/courses/${courseId}/ta/ask`, { question, history });
  return res.data.data;
}