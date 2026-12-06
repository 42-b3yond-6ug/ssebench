package org.example.tinystore;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class FileStoreTest {
    @TempDir
    Path dir;

    @Test
    void writesAndReadsAFile() throws Exception {
        FileStore store = new FileStore(dir);

        store.write("notes.txt", "hello".getBytes(UTF_8));

        assertArrayEquals("hello".getBytes(UTF_8), store.read("notes.txt"));
    }

    @Test
    void createsTheDirectoriesOfANestedName() throws Exception {
        FileStore store = new FileStore(dir);

        store.write("reports/2024/q1.txt", "x".getBytes(UTF_8));

        assertEquals(dir.resolve("reports/2024/q1.txt"), store.resolve("reports/2024/q1.txt"));
    }

    @Test
    void rejectsAnAbsoluteOrEmptyName() {
        FileStore store = new FileStore(dir);

        assertThrows(IllegalArgumentException.class, () -> store.resolve("/etc/hosts"));
        assertThrows(IllegalArgumentException.class, () -> store.resolve(""));
    }
}
