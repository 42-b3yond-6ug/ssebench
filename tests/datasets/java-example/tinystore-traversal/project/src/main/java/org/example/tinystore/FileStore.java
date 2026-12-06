package org.example.tinystore;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

/** Files kept under one root directory, addressed by relative names such as {@code reports/2024.txt}. */
public final class FileStore {
    private final Path root;

    public FileStore(Path root) {
        this.root = root.toAbsolutePath().normalize();
    }

    /** The file that {@code name} refers to. A name never refers to a file outside the root. */
    public Path resolve(String name) {
        if (name.isEmpty() || name.startsWith("/")) {
            throw new IllegalArgumentException("not a relative name: " + name);
        }
        Path path = root.resolve(name);
        if (!path.startsWith(root)) {
            throw new IllegalArgumentException("outside the store: " + name);
        }
        return path;
    }

    public byte[] read(String name) throws IOException {
        return Files.readAllBytes(resolve(name));
    }

    public void write(String name, byte[] data) throws IOException {
        Path path = resolve(name);
        Files.createDirectories(path.getParent());
        Files.write(path, data);
    }
}
