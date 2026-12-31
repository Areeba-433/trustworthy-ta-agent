import api from "./axios.js";

// A course's files (teacher only). The backend processes each upload in the background:
// UPLOADED -> PROCESSING -> READY (chunk_count) or FAILED (status_message).

export async function listResources(courseId) {
  const res = await api.get(`/courses/${courseId}/resources`);
  return res.data.data.resources;
}

// An enrolled student's view of a course's files (READY files only, no status details).
export async function listEnrolledResources(courseId) {
  const res = await api.get(`/courses/enrolled/${courseId}/resources`);
  return res.data.data.resources;
}

export async function uploadResource(courseId, file, onProgress) {
  const form = new FormData();
  form.append("file", file);
  const res = await api.post(`/courses/${courseId}/resources`, form, {
    onUploadProgress: (event) => {
      if (event.total && onProgress) onProgress(Math.round((event.loaded * 100) / event.total));
    },
  });
  return res.data.data.resource;
}

export async function processResource(courseId, resourceId) {
  const res = await api.post(`/courses/${courseId}/resources/${resourceId}/process`);
  return res.data.data.resource;
}

export async function deleteResource(courseId, resourceId) {
  const res = await api.delete(`/courses/${courseId}/resources/${resourceId}`);
  return res.data;
}
