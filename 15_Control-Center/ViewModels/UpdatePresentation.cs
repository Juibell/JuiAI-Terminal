using System.Text.Json.Nodes;

namespace JuiAI.ControlCenter.ViewModels;

internal static class UpdatePresentation
{
    internal static int Available(JsonNode? job) => job?["tools"] is JsonObject tools
        ? tools.Count(t => t.Value?["phase"]?.ToString() == "Update available") : 0;

    internal static string Status(JsonNode job)
    {
        var status = job["status"]?.ToString() ?? "";
        return status == "failed" && job["result"]?["updated"] is JsonArray { Count: > 0 }
            && job["result"]?["failed"] is JsonArray { Count: > 0 } ? "Partially updated" : status;
    }

    internal static (string Phase, string? Detail) Tool(JsonNode? job, string id)
    {
        var result = job?["result"];
        var row = job?["tools"]?[id] ?? result?["tools"]?[id];
        if (row?["phase"]?.GetValue<string>() is string phase)
            return (phase, row["detail"]?.GetValue<string>());
        if (job?["status"]?.ToString() is "running" or "queued") return ("Waiting", null);
        if (result?["failed"] is JsonArray failures)
        {
            var failure = failures.FirstOrDefault(f => f?["tool"]?.ToString() == id);
            if (failure != null) return ("Failed", failure["error"]?.GetValue<string>());
        }
        if (result?["updated"] is JsonArray updates && updates.Any(x => x?.ToString() == id))
            return ("Updated", null);
        var installed = (result?["installed_after"]?[id] ?? result?["installed"]?[id])?.ToString();
        var latest = result?["latest_releases"]?[id]?.ToString();
        if (latest != null && installed?.TrimStart('v') == latest.TrimStart('v')) return ("Up to date", null);
        if (job?["status"]?.ToString() == "deferred") return ("Deferred", null);
        if (latest != null) return ("Update available", null);
        return ("Installation directory", null);
    }
}
