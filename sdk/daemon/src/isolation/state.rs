//! What a user can leave behind outside its own directories, and removing it.
//!
//! The images take write access for others away from everything but the
//! sticky temporary directories (images/common/setup-source.sh), so a user
//! without a home of its own can keep files only there, and SysV IPC objects
//! in the kernel. The checks that grade must not find what an earlier check
//! left: a marker file would tell one build from another.

use std::fs;
use std::io;
use std::path::Path;

use super::fs::remove_owned_by_except;

/// The world-writable directories a container has. Each is searched, without
/// following links, for entries of the user.
pub const SHARED_DIRS: [&str; 6] = [
    "/tmp",
    "/var/tmp",
    "/dev/shm",
    "/dev/mqueue",
    "/run/lock",
    "/var/lock",
];

/// Remove the files the user `uid` has in [`SHARED_DIRS`], except below
/// `keep`, and its SysV IPC objects. Its processes must be gone.
pub fn remove_state_of(uid: u32, keep: &[&Path]) -> io::Result<()> {
    for dir in SHARED_DIRS {
        remove_owned_by_except(Path::new(dir), uid, keep)?;
    }
    remove_ipc_of(uid)
}

/// The kinds of SysV IPC object.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum IpcKind {
    Shm,
    Sem,
    Msg,
}

/// The kinds of SysV IPC object, with their /proc/sysvipc table and the
/// column of the owner's uid and of the creator's uid in it.
const IPC_TABLES: [(IpcKind, &str, usize, usize); 3] = [
    (IpcKind::Shm, "/proc/sysvipc/shm", 7, 9),
    (IpcKind::Sem, "/proc/sysvipc/sem", 4, 6),
    (IpcKind::Msg, "/proc/sysvipc/msg", 7, 9),
];

/// Remove every shared memory segment, semaphore set and message queue that
/// `uid` owns or created.
///
/// The kernel lets only the owner or the creator of an object remove it,
/// unless the caller has CAP_SYS_ADMIN, which the daemon does not, so root
/// cannot remove what another user left. A child process removes them with
/// `uid` as its effective uid, which is always one of the two.
pub fn remove_ipc_of(uid: u32) -> io::Result<()> {
    let mut objects = Vec::new();
    for (kind, table, owner, creator) in IPC_TABLES {
        let text = match fs::read_to_string(table) {
            Ok(text) => text,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        objects.extend(
            ipc_ids_of(&text, uid, owner, creator)
                .into_iter()
                .map(|id| (kind, id)),
        );
    }
    remove_ipc_as(uid, &objects).map_err(|e| {
        io::Error::new(
            e.kind(),
            format!("failed to remove the SysV IPC objects of uid {uid}: {e}"),
        )
    })
}

/// Remove `objects` with `uid` as the effective uid.
fn remove_ipc_as(uid: u32, objects: &[(IpcKind, libc::c_int)]) -> io::Result<()> {
    if objects.is_empty() {
        return Ok(());
    }
    as_effective_uid(uid, || remove_ipc(objects))
}

/// Remove `objects`. Only system calls, so a forked child may run it.
fn remove_ipc(objects: &[(IpcKind, libc::c_int)]) -> io::Result<()> {
    for &(kind, id) in objects {
        // SAFETY: the calls take an id and a null buffer, which IPC_RMID
        // does not use; an id that is already gone gives EINVAL or EIDRM.
        let rc = unsafe {
            match kind {
                IpcKind::Shm => libc::shmctl(id, libc::IPC_RMID, std::ptr::null_mut()),
                IpcKind::Sem => libc::semctl(id, 0, libc::IPC_RMID),
                IpcKind::Msg => libc::msgctl(id, libc::IPC_RMID, std::ptr::null_mut()),
            }
        };
        if rc < 0 {
            let e = io::Error::last_os_error();
            if !matches!(e.raw_os_error(), Some(libc::EINVAL | libc::EIDRM)) {
                return Err(e);
            }
        }
    }
    Ok(())
}

/// Run `f` in a forked child whose effective uid is `uid` and wait for it.
///
/// Only the child changes its credentials, so the daemon's own stay as they
/// are. Its real and saved uids stay root's, so no process of `uid` can
/// signal or trace it, and it is made undumpable, after the switch that would
/// reset that to the host's `fs.suid_dumpable`, so none can read the memory
/// it shares with the daemon at fork. `f` runs after a
/// fork of a multithreaded process: it must not allocate or take locks.
fn as_effective_uid(uid: u32, f: impl FnOnce() -> io::Result<()>) -> io::Result<()> {
    // SAFETY: the child makes only system calls (through `f`, which must do
    // the same) and leaves with _exit, so it touches no state that another
    // thread of the daemon may have held at fork.
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        return Err(io::Error::last_os_error());
    }
    if pid == 0 {
        // SAFETY: prctl and setresuid take plain integers; -1 keeps the real
        // and the saved uid. The raw system call changes this thread alone,
        // which is the whole child, without glibc's signalling of threads
        // that the fork did not copy.
        let errno = unsafe {
            if libc::syscall(
                libc::SYS_setresuid,
                -1 as libc::c_long,
                libc::c_long::from(uid),
                -1 as libc::c_long,
            ) < 0
                || libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0) < 0
            {
                Err(io::Error::last_os_error())
            } else {
                f()
            }
        }
        .err()
        .map(|e| e.raw_os_error().unwrap_or(libc::EIO));
        // SAFETY: _exit ends the child without running the daemon's
        // destructors or atexit handlers.
        unsafe { libc::_exit(errno.map_or(0, |e| e.clamp(1, 255))) }
    }
    let mut status = 0;
    loop {
        // SAFETY: pid is our child, and status a valid place to write to.
        if unsafe { libc::waitpid(pid, &mut status, 0) } == pid {
            break;
        }
        let e = io::Error::last_os_error();
        if e.kind() != io::ErrorKind::Interrupted {
            return Err(e);
        }
    }
    match (libc::WIFEXITED(status), libc::WEXITSTATUS(status)) {
        (true, 0) => Ok(()),
        (true, errno) => Err(io::Error::from_raw_os_error(errno)),
        _ => Err(io::Error::other(format!(
            "the process that took uid {uid} ended with status {status}"
        ))),
    }
}

/// The ids in a /proc/sysvipc table (its second column) of the rows whose
/// owner or creator is `uid`.
fn ipc_ids_of(table: &str, uid: u32, owner: usize, creator: usize) -> Vec<libc::c_int> {
    table
        .lines()
        .skip(1)
        .filter_map(|line| {
            let fields: Vec<&str> = line.split_whitespace().collect();
            let is = |i: usize| fields.get(i).and_then(|f| f.parse::<u32>().ok()) == Some(uid);
            (is(owner) || is(creator))
                .then(|| fields.get(1).and_then(|f| f.parse().ok()))
                .flatten()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_the_ipc_objects_of_a_user() {
        let shm = "       key      shmid perms       size  cpid  lpid nattch   uid   gid  cuid  cgid\n\
                            0         17   600       1024   10    10      0   999   999   999   999\n\
                            0         18   600       1024   10    10      0     0     0   999   999\n\
                            0         19   600       1024   10    10      0     0     0     0     0\n";
        assert_eq!(ipc_ids_of(shm, 999, 7, 9), vec![17, 18]);
        let sem = "       key      semid perms      nsems   uid   gid  cuid  cgid\n\
                            0          5   600          1   999   999   999   999\n";
        assert_eq!(ipc_ids_of(sem, 999, 4, 6), vec![5]);
        assert!(ipc_ids_of(sem, 1000, 4, 6).is_empty());
    }

    /// A shared memory segment, a semaphore set and a message queue, made
    /// by the calling process.
    fn make_ipc_objects() -> [(IpcKind, libc::c_int); 3] {
        // SAFETY: the calls take plain integers.
        let objects = unsafe {
            [
                (
                    IpcKind::Shm,
                    libc::shmget(libc::IPC_PRIVATE, 4096, libc::IPC_CREAT | 0o600),
                ),
                (
                    IpcKind::Sem,
                    libc::semget(libc::IPC_PRIVATE, 1, libc::IPC_CREAT | 0o600),
                ),
                (
                    IpcKind::Msg,
                    libc::msgget(libc::IPC_PRIVATE, libc::IPC_CREAT | 0o600),
                ),
            ]
        };
        for (kind, id) in objects {
            assert!(
                id >= 0,
                "could not make a {kind:?}: {}",
                io::Error::last_os_error()
            );
        }
        objects
    }

    /// Whether the kernel still lists the object.
    fn listed(kind: IpcKind, id: libc::c_int) -> bool {
        let (_, table, _, _) = IPC_TABLES.into_iter().find(|t| t.0 == kind).unwrap();
        fs::read_to_string(table)
            .unwrap()
            .lines()
            .skip(1)
            .any(|line| line.split_whitespace().nth(1).and_then(|f| f.parse().ok()) == Some(id))
    }

    #[test]
    fn removes_ipc_objects_as_their_user() {
        // SAFETY: geteuid has no preconditions.
        let uid = unsafe { libc::geteuid() };
        let objects = make_ipc_objects();
        remove_ipc_as(uid, &objects).unwrap();
        for (kind, id) in objects {
            assert!(!listed(kind, id), "{kind:?} {id} is still there");
        }
        // An object that is already gone is not an error.
        remove_ipc_as(uid, &objects).unwrap();
    }

    /// The case the daemon meets: root, without CAP_SYS_ADMIN in a
    /// container, removes what another user made. Runs only as root.
    #[test]
    fn root_removes_the_ipc_objects_of_another_user() {
        const NOBODY: u32 = 65534;
        // SAFETY: geteuid has no preconditions.
        if unsafe { libc::geteuid() } != 0 {
            eprintln!("skipped: needs root");
            return;
        }
        let mut fds = [0; 2];
        // SAFETY: fds has room for the two descriptors.
        assert_eq!(unsafe { libc::pipe(fds.as_mut_ptr()) }, 0);
        // SAFETY: the child makes only system calls and leaves with _exit.
        let pid = unsafe { libc::fork() };
        assert!(pid >= 0);
        if pid == 0 {
            // SAFETY: plain system calls on the pipe and integers.
            unsafe {
                if libc::setresuid(NOBODY, NOBODY, NOBODY) != 0 {
                    libc::_exit(1);
                }
                let ids = [
                    libc::shmget(libc::IPC_PRIVATE, 4096, libc::IPC_CREAT | 0o600),
                    libc::semget(libc::IPC_PRIVATE, 1, libc::IPC_CREAT | 0o600),
                    libc::msgget(libc::IPC_PRIVATE, libc::IPC_CREAT | 0o600),
                ];
                let size = std::mem::size_of_val(&ids);
                let written = libc::write(fds[1], ids.as_ptr().cast(), size);
                libc::_exit(i32::from(written != size as isize));
            }
        }
        let mut status = 0;
        let mut ids: [libc::c_int; 3] = [0; 3];
        // SAFETY: pid is our child; ids has room for what it writes.
        unsafe {
            libc::close(fds[1]);
            assert_eq!(libc::waitpid(pid, &mut status, 0), pid);
            libc::read(fds[0], ids.as_mut_ptr().cast(), std::mem::size_of_val(&ids));
            libc::close(fds[0]);
        }
        assert!(libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0);
        let objects = [
            (IpcKind::Shm, ids[0]),
            (IpcKind::Sem, ids[1]),
            (IpcKind::Msg, ids[2]),
        ];
        for (kind, id) in objects {
            assert!(
                id >= 0 && listed(kind, id),
                "the child did not make a {kind:?}"
            );
        }
        remove_ipc_as(NOBODY, &objects).unwrap();
        for (kind, id) in objects {
            assert!(!listed(kind, id), "{kind:?} {id} is still there");
        }
        // SAFETY: geteuid has no preconditions.
        assert_eq!(unsafe { libc::geteuid() }, 0, "the caller's uid changed");
    }
}
