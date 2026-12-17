import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { ErrorNote } from "../components/ui";
import { dateTime } from "../format";

export default function SettingsPage() {
  const client = useQueryClient();
  const [name, setName] = useState("");
  const keys = useQuery({ queryKey: ["api-keys"], queryFn: api.apiKeys });
  const refresh = () => client.invalidateQueries({ queryKey: ["api-keys"] });
  const create = useMutation({
    mutationFn: () => api.createApiKey(name.trim()),
    onSuccess: () => {
      setName("");
      return refresh();
    },
  });
  const revoke = useMutation({ mutationFn: api.revokeApiKey, onSuccess: refresh });
  const secret = create.data?.secret;

  return (
    <div className="page narrow">
      <h1>API keys</h1>
      <p>Monitoring tools use a key to send alerts. A key can send alerts and nothing else.</p>
      <form
        className="inline"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) create.mutate();
        }}
      >
        <label>
          Name
          <input
            maxLength={120}
            placeholder="Grafana production"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <button className="primary" disabled={create.isPending || !name.trim()}>
          Create key
        </button>
      </form>
      {create.error && <ErrorNote error={create.error} />}
      {secret && (
        <div className="secret" role="status">
          <p>Copy this key now. It will not be shown again.</p>
          <code>{secret}</code>
          <pre>{`curl -X POST ${location.origin}/v1/alerts/batch \\
  -H "Authorization: Bearer ${secret}" \\
  -H "Content-Type: application/json" \\
  -d '{"alerts": [{"external_id": "test-1", "service": "checkout",
       "severity": "high", "title": "Error rate at 12%",
       "occurred_at": "${new Date().toISOString()}"}]}'`}</pre>
        </div>
      )}
      {keys.error && <ErrorNote error={keys.error} />}
      {revoke.error && <ErrorNote error={revoke.error} />}
      {keys.data && (
        <div className="scroll-x">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Starts with</th>
                <th>Created</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {keys.data.map((k) => (
                <tr key={k.id}>
                  <td>{k.name}</td>
                  <td>
                    <code>{k.prefix}</code>
                  </td>
                  <td>{dateTime(k.created_at)}</td>
                  <td>
                    {k.revoked_at ? (
                      "Revoked"
                    ) : (
                      <button
                        aria-label={`Revoke ${k.name}`}
                        disabled={revoke.isPending}
                        onClick={() => {
                          if (confirm(`Revoke "${k.name}"? Tools using it stop sending at once.`))
                            revoke.mutate(k.id);
                        }}
                      >
                        Revoke
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
