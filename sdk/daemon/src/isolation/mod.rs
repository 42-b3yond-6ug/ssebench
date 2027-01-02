//! Running what the agent wrote without privileges.
//!
//! The daemon runs as root, so it can read the task's hidden material and
//! write the grade. The task scripts it runs for a check build and test the
//! agent's source tree, so they execute code the agent wrote. They run as a
//! dedicated runner account instead, in a private copy of what the check
//! needs (see [`TaskRunner`]). When the agent phase ends, the agent's own
//! processes are killed (see [`agent_account`]), and those of the web UI's
//! assistant, which a person can use meanwhile (see [`assistant_account`]).

mod account;
mod exec;
mod fs;
mod runner;
mod state;
mod task_files;

pub use account::{
    Account, agent_account, assistant_account, effective_uid, is_root, parse_passwd,
};
pub use exec::{
    LineReader, TrackedGroup, kill_all_processes_of, kill_live_groups, processes_of, run_captured,
    run_captured_reading, run_captured_within,
};
pub use fs::{
    chmod_dir, copy_file, copy_tree, cut_deep_folders, remove_owned_by, remove_owned_by_except,
    remove_tree, set_times, strip_other_write, write_new_file,
};
pub use runner::{TaskRunner, Workspace, pristine_dir};
pub use state::{SHARED_DIRS, remove_ipc_of, remove_state_of};
pub use task_files::TaskFiles;
