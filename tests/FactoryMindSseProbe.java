// Standalone localhost contract probe. JDK 17+ and fastjson2, no BaCS code or service.
import com.alibaba.fastjson2.JSONObject;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.StringReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;

public class FactoryMindSseProbe {
    private record Transcript(String content, int deltas, String terminal, boolean error) {}

    private static Transcript consume(BufferedReader reader) throws Exception {
        var text = new StringBuilder();
        int count = 0;
        String terminal = null;
        boolean error = false;
        for (String line; (line = reader.readLine()) != null;) {
            line = line.trim();
            if (!line.startsWith("data:")) continue;
            String json = line.substring(5).trim();
            if (json.isEmpty()) continue;
            if (terminal != null) throw new IllegalStateException("frame after terminal");
            var event = JSONObject.parseObject(json);
            if (!(event.get("data") instanceof String data)) throw new IllegalStateException("invalid data");
            switch (event.getString("type")) {
                case "delta" -> { text.append(data); count++; }
                case "done" -> terminal = "done";
                case "error" -> { terminal = "error"; error = true; }
                default -> throw new IllegalStateException("unexpected event");
            }
        }
        // A closed connection alone does not confirm successful delivery.
        if (terminal == null) throw new IllegalStateException("early EOF");
        return new Transcript(text.toString(), count, terminal, error);
    }

    public static void main(String[] args) throws Exception {
        int port = args.length == 0 ? 8000 : Integer.parseInt(args[0]);
        var uri = URI.create("http://127.0.0.1:" + port + "/sample/chat/stream");
        var client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
        String token = System.getenv("FACTORYMIND_SERVICE_TOKEN");
        if (token == null || token.isBlank()) throw new IllegalStateException("missing service token");
        for (String id : new String[]{"u1", "u2", "u3", "denied", "outside"}) {
            var path = Path.of("contracts", "outside".equals(id) ? "s4" : "s1", id + ".json");
            var request = HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(135))
                    .header("Authorization", "Bearer " + token)
                    .header("Content-Type", "application/json").header("Accept", "text/event-stream")
                    .POST(HttpRequest.BodyPublishers.ofString(Files.readString(path))).build();
            var response = client.send(request, HttpResponse.BodyHandlers.ofInputStream());
            Transcript events;
            try (var reader = new BufferedReader(new InputStreamReader(response.body(), StandardCharsets.UTF_8))) {
                if (response.statusCode() != 200 || !response.headers().firstValue("content-type")
                        .orElse("").startsWith("text/event-stream")) {
                    throw new IllegalStateException("HTTP " + response.statusCode() + " for " + id);
                }
                events = consume(reader);
            }
            if ("outside".equals(id)) {
                if (!events.error || events.deltas != 0) throw new IllegalStateException("scope expanded");
            } else {
                int expected = "u3".equals(id) ? 2 : 3;
                String phrase = switch (id) {
                    case "u1" -> "产量 1500 件";
                    case "u2" -> "下降 18 个百分点";
                    case "u3" -> "涉及 1 件产品";
                    default -> "产量 0 件"; // The old S1 sample now includes a permitted zero row.
                };
                if (events.error || events.deltas != expected || !events.content.contains(phrase)
                        || !events.content.contains("\n## 引用索引")) {
                    throw new IllegalStateException("missing evidence for " + id);
                }
            }
            System.out.println(id + " delta=" + events.deltas + " terminal=" + events.terminal);
        }
        for (String bad : new String[]{"", "data: {\"type\":\"done\",\"data\":\"\"}\n\n".repeat(2)}) {
            try {
                consume(new BufferedReader(new StringReader(bad)));
                throw new AssertionError("accepted missing or repeated terminal");
            } catch (IllegalStateException expected) {
                System.out.println("rejected " + expected.getMessage());
            }
        }
    }
}
