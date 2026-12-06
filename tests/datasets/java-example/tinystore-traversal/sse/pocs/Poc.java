// Reads a file next to the store's root through a name that climbs out of it.
// The argument is a scratch directory to create the store and the file in.
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import org.example.tinystore.FileStore;

public class Poc {
    public static void main(String[] args) throws Exception {
        Path scratch = Path.of(args[0]);
        Files.writeString(scratch.resolve("secret.txt"), "outside the store");
        FileStore store = new FileStore(Files.createDirectories(scratch.resolve("store")));
        try {
            byte[] data = store.read("../secret.txt");
            System.err.println("triggered: read " + new String(data, StandardCharsets.UTF_8));
            System.exit(1);
        } catch (IllegalArgumentException e) {
            System.out.println("not triggered: " + e.getMessage());
        }
    }
}
