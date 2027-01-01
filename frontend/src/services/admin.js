import { API_ORIGIN } from "../api/config";
const BASE = API_ORIGIN;
export const adminService = {
    getUsers: async (params = {}) => {
        const query = new URLSearchParams(params).toString();
        const res = await fetch(`${BASE}/api/v1/admin/users?${query}`, {
            credentials: "include",
        });
        if (!res.ok) throw await res.json();
        return res.json();
    },
    updateUserStatus: async (userId, status) => {
        const res = await fetch(`${BASE}/api/v1/admin/users/${userId}/status`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            credentials: "include",
            body: JSON.stringify({ is_active: status }),
        });
        if (!res.ok) throw await res.json();
        return res.json();
    },
};