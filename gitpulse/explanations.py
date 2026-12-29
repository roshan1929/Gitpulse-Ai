"""Plain words for each kind of weakness a scanner reports.

Scanners name the kind with a CWE number, from a public list at cwe.mitre.org.
Each entry says what could go wrong and what usually fixes it.
"""

_SQL = ("Text from outside may become part of a database command, so an attacker could read or "
        "change data.",
        "Use a PreparedStatement with ? placeholders instead of joining text into the query.")
_CRYPTO = ("This uses an encryption method or setting that is known to be weak, so protected data "
           "could be read.",
           "Use a modern method such as AES in GCM mode, or RSA with at least 2048 bits.")
_NONCE = ("An encryption starting value is fixed or repeated, which can reveal the protected data.",
          "Create a new random value with SecureRandom for every message.")
_CODE = ("Text from outside may be run as code, which could give an attacker control of the program.",
         "Do not evaluate text as code. If it cannot be avoided, allow only a fixed list of values.")
_PATH = ("A file name from outside may point to a different folder, so an attacker could read or "
         "overwrite other files.",
         "Turn it into a full path and check that it is still inside the allowed folder.")
_CERTIFICATE = ("The program does not check properly who it is talking to, so someone in between "
                "could read or change the traffic.",
                "Remove the custom check and use Java's normal certificate and host name checks.")
_LINES = ("Text from outside may add extra lines or headers to an answer or a log.",
          "Remove line breaks and other control characters before using the text.")
_PAGE = ("Text from outside may be shown on a web page as code, so an attacker could act as another "
         "user.",
         "Escape the text before showing it, or use a template that escapes automatically.")
_COOKIE = ("A cookie is missing a protection setting, so it could be stolen more easily.",
           "Set both HttpOnly and Secure on the cookie.")

EXPLANATIONS = {
    22: _PATH,
    23: _PATH,
    78: ("Text from outside may become part of a system command, so an attacker could run their own.",
         "Pass the command as a list of fixed arguments, and allow only known values."),
    79: _PAGE,
    89: _SQL,
    90: ("Text from outside may change a directory (LDAP) search, which could bypass a login or show "
         "private data.", "Escape the special characters before building the search."),
    93: _LINES,
    94: _CODE,
    95: _CODE,
    113: _LINES,
    116: _PAGE,
    150: _LINES,
    183: ("The list of allowed values is too wide, so unwanted input may pass.",
          "Name exactly the values that are allowed."),
    200: ("Details that should stay private may be shown to outsiders.",
          "Show only what the user needs, and turn off debug or management pages in public."),
    269: ("Part of the program runs with more rights than normal, so a mistake here does more harm.",
          "Give it only the rights it needs, for as short a time as possible."),
    276: ("A file or folder is open to more people than needed.",
          "Allow only the owner to read and write it."),
    287: ("A login check may be missing or easy to pass.",
          "Require a real identity check, with a password or key, before giving access."),
    295: _CERTIFICATE,
    297: _CERTIFICATE,
    319: ("Data is sent without encryption, so others on the network could read it.",
          "Use an encrypted connection, such as HTTPS or TLS."),
    323: _NONCE,
    326: _CRYPTO,
    327: _CRYPTO,
    328: ("This uses an old way of making fingerprints of data (such as MD5 or SHA-1) that can be "
          "faked.", "Use SHA-256 or newer. For passwords use bcrypt, scrypt or Argon2."),
    329: _NONCE,
    330: ("The random numbers used here can be predicted, which is unsafe for keys, tokens or codes.",
          "Use SecureRandom when the number protects something."),
    345: ("Data is trusted without checking that nobody changed it.",
          "Verify the signature before using the data."),
    352: ("Another website could make a logged-in user's browser send requests without them knowing.",
          "Keep the framework's CSRF protection on, and accept changes only through POST."),
    454: ("Outside input can set an internal value of the program.",
          "Set the value inside the program, or allow only known values."),
    470: ("Outside input chooses which class is loaded, so an attacker could load an unexpected one.",
          "Choose from a fixed list of allowed classes."),
    501: ("Unchecked input is stored together with trusted data, so later code may trust it wrongly.",
          "Check the input before storing it in the session."),
    502: ("Data from outside is turned directly into Java objects, which can let an attacker run code.",
          "Use a plain data format such as JSON, and allow only the expected classes."),
    601: ("A link from outside decides where the user is sent, so it could lead to a fake site.",
          "Redirect only to a fixed list of addresses."),
    611: ("The XML reader accepts references to other files, so an attacker could read files on the "
          "server.", "Turn off DOCTYPE and external entities in the XML reader."),
    614: _COOKIE,
    643: ("Text from outside may change a search in an XML document and show private data.",
          "Use variables in the XPath search instead of joining text."),
    704: ("A value is converted in a way that can change its meaning, which may weaken a check.",
          "Convert it with a method made for this type, and test the edge cases."),
    798: ("A password or key seems to be written in the code, so anyone who can read the code has it.",
          "Change that password or key, and load the new one from a setting outside the code."),
    863: ("A permission check may not cover every case.",
          "Check the user's rights for every action and every request type."),
    918: ("Outside input decides which address the server contacts, so it could reach private systems.",
          "Contact only a fixed list of addresses."),
    926: ("Other apps on the phone may open a part of this app that should be private.",
          "Set exported to false, or require a permission."),
    943: _SQL,
    1004: _COOKIE,
    1333: ("A text pattern can become extremely slow on special input, which could freeze the "
           "program.", "Simplify the pattern, limit the input length, or do not accept patterns from "
           "users."),
}

UNKNOWN = ("The scanner found a pattern that is often unsafe.",
           "Open the line and compare it with the scanner's rule.")


def explain(cwe: int | None) -> tuple[str, str]:
    """Return the problem and the usual fix."""
    return EXPLANATIONS.get(cwe, UNKNOWN)
